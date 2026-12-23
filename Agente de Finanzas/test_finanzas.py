from contextlib import closing
from io import BytesIO
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
import unittest

from app import crear_app
from demo import FuentesDemo
from finanzas import FuentesHTTP, conectar


class FuentesPrueba(FuentesDemo):
    caida = False
    fallar_acuse = False
    cantidad_guia = None
    version_guia = None

    def guia(self, guia):
        if self.caida:
            raise OSError("Logística desconectada")
        respuesta = super().guia(guia)
        if self.cantidad_guia is not None:
            respuesta["items"][0]["cantidad"] = self.cantidad_guia
        if self.version_guia is not None:
            respuesta["trazabilidad"]["version"] = self.version_guia
        return respuesta

    def confirmar(self, evento):
        if self.fallar_acuse:
            raise OSError("Sin respuesta para el acuse")
        return super().confirmar(evento)


class FinanzasTests(unittest.TestCase):
    def setUp(self):
        directorio = TemporaryDirectory()
        self.addCleanup(directorio.cleanup)
        self.db = Path(directorio.name) / "pruebas.sqlite"
        self.fuentes = FuentesPrueba()
        app = crear_app(self.db, self.fuentes, demo=True, lector=self.leer_prueba)
        self.client = app.test_client()
        self.client.get("/")
        with self.client.session_transaction() as sesion:
            self.token = sesion["csrf"]
        self.orden = "2026-002398"
        self.client.post("/sincronizar", data={"csrf": self.token})

    def leer_prueba(self, tipo, nombre, datos):
        self.assertEqual((tipo, nombre), ("constancia", "constancia-demo.pdf"))
        self.assertTrue(datos.startswith(b"%PDF"))
        return {"referencia": "CONF-AI", "numero_oc": "OC 2398", "id_guia": "GR-DEMO-01",
                "fecha": "2026-12-10", "confirmante": "Receptor leído", "conforme": True,
                "observaciones": "", "campos_dudosos": [], "items": [
                    {"id_producto": "B86025321", "descripcion": "", "cantidad": 8,
                     "campos_dudosos": ["cantidad"]}
                ]}, "OpenAI simulada"

    def post(self, accion, **campos):
        return self.client.post(f"/pedidos/{self.orden}/decidir", follow_redirects=True,
                                data={"csrf": self.token, "actor": "Ana demo", "accion": accion, **campos})

    def conformidad(self, cantidad=10):
        return self.post("conformidad", referencia="CONF-DEMO", fecha="2026-12-10",
                         confirmante="Cliente demo", cantidad_B86025321=cantidad)

    def facturar(self, importe="250.00", vencimiento="2026-12-25"):
        return self.post("facturar", emision="2026-12-10",
                         vencimiento=vencimiento, importe=importe)

    def consultar(self, sql):
        with closing(conectar(self.db)) as db:
            return db.execute(sql).fetchall()

    def test_sincronizar_muestra_bandeja_y_permite_elegir_expediente(self):
        with patch.object(self.fuentes, "expediente", wraps=self.fuentes.expediente) as consultar_expediente:
            respuesta = self.client.post("/sincronizar", data={"csrf": self.token}, follow_redirects=True)
            listado = respuesta.get_data(as_text=True)
            self.assertEqual(respuesta.request.path, "/")
            self.assertIn("Expedientes despachados", listado)
            self.assertIn('href="/pedidos/PED-2398"', listado)
            self.assertIn('href="/pedidos/PED-2399"', listado)
            self.assertIn("OC vinculada", listado)
            self.assertNotIn("Conformidad del cliente", listado)
            consultar_expediente.assert_not_called()
            elegido = self.client.get("/pedidos/PED-2399").get_data(as_text=True)
            consultar_expediente.assert_called_once_with("2026-002399")
            self.assertIn("Pedido PED-2399", elegido)
            self.assertIn("Volver a expedientes despachados", elegido)
        por_pedido = self.client.get("/?q=ped-2399").get_data(as_text=True)
        self.assertIn("PED-2399", por_pedido)
        self.assertNotIn("PED-2398", por_pedido)
        self.assertEqual(self.client.get("/pedidos/2026-002399").status_code, 200)

    def test_asistente_usa_datos_locales_y_atajos_sin_ia(self):
        with patch("sie_documentos.responder_asistente", return_value="Consulta simulada.") as ia:
            atajo = self.client.post("/asistente", data={"csrf": self.token, "tema": "banco"}).get_data(as_text=True)
            self.assertIn("selecciona un movimiento pendiente", atajo)
            ia.assert_not_called()
            pregunta = self.client.post("/asistente", data={"csrf": self.token, "pregunta": "Estado del pedido PED-2398"})
            self.assertIn("tiene despacho sincronizado y aún no tiene factura registrada", pregunta.get_data(as_text=True))
            ia.assert_not_called()
            otra = self.client.post("/asistente", data={"csrf": self.token, "pregunta": "¿Qué puedo hacer aquí?"})
            self.assertIn("Consulta simulada.", otra.get_data(as_text=True))
            ia.assert_called_once()

    def test_asistente_explica_el_bloqueo_del_pedido_con_la_evaluacion_local(self):
        with patch("sie_documentos.responder_asistente") as ia:
            respuesta = self.client.post("/asistente", data={
                "csrf": self.token, "pregunta": "¿Por qué no puedo facturar el pedido PED-2398?",
            }).get_data(as_text=True)
            self.assertIn("Falta registrar la conformidad del cliente", respuesta)
            ia.assert_not_called()

    def test_asistente_responde_factura_y_explica_despacho_ausente(self):
        self.conformidad()
        self.facturar()
        for pregunta, esperado in (
            ("¿Cuándo vence la factura FP01-000001?", "Vencimiento: 2026-12-25"),
            ("¿Dónde está la factura de la OC 990009?", "pulsa «Sincronizar despachos»"),
        ):
            with self.subTest(pregunta=pregunta):
                respuesta = self.client.post("/asistente", data={"csrf": self.token, "pregunta": pregunta})
                self.assertEqual(respuesta.status_code, 200)
                self.assertIn(esperado, respuesta.get_data(as_text=True))

    def test_normal_registra_factura_y_saldo_una_vez(self):
        listo = self.conformidad().get_data(as_text=True)
        self.assertIn("LISTO PARA FACTURAR", listo)
        factura = self.facturar().get_data(as_text=True)
        self.assertIn("Factura de prueba FP01-000001", factura)
        self.assertIn("S/ 250.00", factura)
        self.assertIn("2026-12-25", factura)
        self.facturar()
        self.assertEqual(len(self.consultar("SELECT * FROM facturas")), 1)
        self.assertEqual(self.consultar("SELECT centavos FROM facturas")[0][0], 25000)
        self.assertEqual(self.consultar("SELECT estado FROM bitacora ORDER BY id DESC")[0][0],
                         "FACTURA_REGISTRADA")

    def test_descarga_y_prepara_whatsapp_solo_para_facturas_registradas(self):
        ruta = f"/pedidos/{self.orden}/factura"
        datos = {"csrf": self.token, "telefono": "+51 912 345 678"}
        self.assertEqual(self.client.get(ruta + ".pdf").status_code, 404)
        self.assertEqual(self.client.post(ruta + "/whatsapp", data=datos).status_code, 404)
        self.conformidad()
        with patch.object(self.fuentes, "pedido", wraps=self.fuentes.pedido) as pedido:
            pedido.side_effect = lambda orden: {
                **FuentesDemo.pedido(self.fuentes, orden), "cliente_telefono": "912345678",
                "entrega": {"receptor": "Recepción de prueba", "direccion": "Av. de prueba"},
            }
            pagina = self.facturar().get_data(as_text=True)
            self.assertIn("Descargar factura PDF", pagina)
            self.assertIn('value="51912345678"', pagina)
        with patch.object(self.fuentes, "expediente", side_effect=AssertionError):
            with self.client.get(ruta + ".pdf") as respuesta:
                self.assertEqual(respuesta.mimetype, "application/pdf")
                self.assertIn("Factura-prueba-FP01-000001.pdf", respuesta.headers["Content-Disposition"])
                self.assertTrue(respuesta.data.startswith(b"%PDF-"))
        chat = self.client.post(ruta + "/whatsapp", data=datos)
        destino = urlsplit(chat.location)
        self.assertEqual((chat.status_code, destino.netloc, destino.path), (303, "wa.me", "/51912345678"))
        self.assertIn("FP01-000001", parse_qs(destino.query)["text"][0])
        invalido = self.client.post(ruta + "/whatsapp", data={**datos, "telefono": "abc"})
        self.assertEqual(invalido.location, f"/pedidos/{self.orden}")

    def test_excepcion_sin_conformidad_no_crea_cuenta(self):
        self.orden = "2026-002399"
        respuesta = self.facturar().get_data(as_text=True)
        self.assertIn("Falta registrar la conformidad", respuesta)
        self.assertIn("S/ 250.00", respuesta)
        self.assertIn("Sin cuenta registrada", respuesta)
        self.assertFalse(self.consultar("SELECT * FROM facturas"))
        self.assertEqual(self.consultar("SELECT estado FROM bitacora")[0][0], "PENDIENTE_DE_REVISION")

    def test_discrepancia_y_caida_bloquean_facturacion(self):
        self.conformidad(cantidad=8)
        self.assertIn("cantidad aceptada", self.facturar().get_data(as_text=True))
        self.conformidad()
        self.fuentes.cantidad_guia = 6
        self.assertIn("guía incompatible", self.facturar().get_data(as_text=True))
        self.fuentes.caida = True
        self.assertIn("guía no disponible", self.facturar().get_data(as_text=True))
        self.assertFalse(self.consultar("SELECT * FROM facturas"))

    def test_evento_persiste_aunque_falle_confirmacion(self):
        with closing(conectar(self.db)) as db, db:
            db.execute("DELETE FROM eventos")
        self.fuentes.fallar_acuse = True
        r = self.client.post("/sincronizar", data={"csrf": self.token}, follow_redirects=True)
        self.assertIn("Falta confirmar", r.get_data(as_text=True))
        self.assertEqual(len(self.consultar("SELECT * FROM eventos")), 2)
        self.fuentes.fallar_acuse = False
        self.client.post("/sincronizar", data={"csrf": self.token})
        self.assertEqual(len(self.consultar("SELECT * FROM eventos")), 2)

    def test_importe_y_vencimiento_deben_coincidir(self):
        self.conformidad()
        self.assertIn("total aprobado", self.facturar(importe="249").get_data(as_text=True))
        self.assertIn("condición de pago", self.facturar(vencimiento="2026-12-26").get_data(as_text=True))
        self.assertFalse(self.consultar("SELECT * FROM facturas"))

    def test_facturacion_bloqueada_si_la_guia_indica_otra_version(self):
        self.conformidad()
        self.fuentes.version_guia = 1
        pantalla = self.facturar().get_data(as_text=True)
        self.assertIn("Revisa el vínculo de OC, pedido y versión de cotización", pantalla)
        self.assertFalse(self.consultar("SELECT * FROM facturas"))

    def test_finanzas_consulta_solo_el_orquestador(self):
        fuentes = FuentesHTTP("http://127.0.0.1:5011", "token-prueba")
        llamadas = []

        def responder(req, timeout):
            llamadas.append((req.get_method(), req.full_url, req.get_header("Authorization")))
            return BytesIO(b"{}")

        with patch("finanzas.urlopen", side_effect=responder):
            fuentes.expediente("2026-002398")
            fuentes.eventos()
            fuentes.confirmar("EV-DEMO")
        self.assertEqual(llamadas, [
            ("GET", "http://127.0.0.1:5011/api/pc4/expedientes/2026-002398", "Bearer token-prueba"),
            ("GET", "http://127.0.0.1:5011/api/pc4/despachos", "Bearer token-prueba"),
            ("POST", "http://127.0.0.1:5011/api/pc4/despachos/EV-DEMO/confirmar", "Bearer token-prueba"),
        ])

    def test_finanzas_bloquea_factura_si_el_orquestador_esta_inaccesible(self):
        self.conformidad()
        with patch.object(self.fuentes, "expediente", side_effect=OSError):
            pantalla = self.facturar().get_data(as_text=True)
        self.assertIn("El Orquestador no entregó un expediente válido", pantalla)
        self.assertFalse(self.consultar("SELECT * FROM facturas"))

    def test_constancia_pdf_se_corrige_antes_de_guardar(self):
        r = self.client.post(f"/pedidos/{self.orden}/leer-constancia", data={
            "csrf": self.token, "archivo": (BytesIO(b"%PDF-constancia-sintetica"), "constancia-demo.pdf"),
        }).get_data(as_text=True)
        self.assertIn("Revisión necesaria", r)
        self.assertIn('value="8"', r)
        self.assertFalse(self.consultar("SELECT * FROM conformidades"))
        token = re.search(r'name="comprobante_pdf" value="([^"]+)"', r).group(1)
        campos = {"comprobante_pdf": token, "orden_revisada": self.orden, "guia_revisada": "GR-DEMO-01",
                  "conforme_expreso": "si", "referencia": "CONF-REVISADA", "fecha": "2026-12-10",
                  "confirmante": "Receptor verificado", "cantidad_B86025321": 10}
        self.post("conformidad", **{**campos, "guia_revisada": "GUIA-ERRONEA"})
        self.assertFalse(self.consultar("SELECT * FROM conformidades"))
        self.assertIn("LISTO PARA FACTURAR", self.post("conformidad", **campos).get_data(as_text=True))
        self.assertEqual(self.consultar("SELECT referencia FROM conformidades")[0][0], "CONF-REVISADA")
        evidencia = json.loads(self.consultar("SELECT evidencia FROM bitacora ORDER BY id DESC")[0][0])
        self.assertEqual(evidencia["lectura_pdf"]["proveedor"], "OpenAI simulada")
        self.assertEqual(evidencia["cantidades"][0]["aceptado"], "10")

    def test_conciliacion_de_cuentas_y_cierre(self):
        self.conformidad()
        self.facturar()
        cxp = b"referencia,tercero,fecha,moneda,saldo_pendiente\nFP-01,Proveedor demo,2026-12-10,PEN,200\n"
        banco = (b"cuenta,id_movimiento,fecha,moneda,importe,referencia\n"
                 b"CTA-01,M-01,2026-12-11,PEN,100,FP01-000001\n"
                 b"CTA-01,M-02,2026-12-12,PEN,-200,FP-01\n"
                 b"CTA-01,M-03,2026-12-13,PEN,50,\n")
        for tipo, datos in (("CXP", cxp), ("banco", banco), ("banco", banco)):
            r = self.client.post("/conciliacion/importar", follow_redirects=True, data={
                "csrf": self.token, "tipo": tipo, "archivo": (BytesIO(datos), "demo.csv"),
            })
            self.assertEqual(r.status_code, 200)
        self.assertEqual(len(self.consultar("SELECT id FROM movimientos_banco")), 3)
        cuenta_por_tipo = {r["tipo"]: r["id"] for r in self.consultar("SELECT id,tipo FROM cuentas_pendientes")}
        for movimiento, tipo in ((1, "CXC"), (2, "CXP"), (3, "CXC")):
            self.client.post("/conciliacion/aplicar", data={"csrf": self.token, "actor": "Ana demo",
                             "movimiento_id": movimiento, "documento_id": cuenta_por_tipo[tipo]})
        self.assertEqual(len(self.consultar("SELECT * FROM aplicaciones_banco")), 2)
        r = self.client.get(f"/pedidos/{self.orden}").get_data(as_text=True)
        self.assertIn("S/ 150.00", r)
        r = self.client.post("/conciliacion/cierre", data={"csrf": self.token, "cuenta": "CTA-01",
                             "moneda": "PEN", "desde": "2026-12-11", "hasta": "2026-12-13",
                             "apertura": "1000", "cierre": "950"}).get_data(as_text=True)
        self.assertIn("Diferencia PEN 0.00", r)
        self.assertIn("1 sin aplicar", r)


if __name__ == "__main__":
    unittest.main()


class TestFolioAutomatico(unittest.TestCase):
    def test_folio_correlativo_y_sin_repetir(self):
        import sqlite3
        import finanzas as f
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE facturas(orden TEXT, folio TEXT)")
        self.assertEqual(f.siguiente_folio(db), "FP01-000001")
        db.execute("INSERT INTO facturas VALUES ('2026-000001','FP01-000001')")
        db.execute("INSERT INTO facturas VALUES ('2026-000002','FP01-000007')")
        self.assertEqual(f.siguiente_folio(db), "FP01-000008")
        self.assertEqual(f.siguiente_folio(db, ocupado=lambda folio: folio == "FP01-000008"), "FP01-000009")
