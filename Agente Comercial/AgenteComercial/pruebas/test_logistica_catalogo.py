"""Pruebas del catálogo de integración con el agente de Logística."""
import csv
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from app import logistica_directa
from app.db import conectar, inicializar
from app.seed import ASESOR_EMAIL, sembrar
from pruebas.test_web import Web


class ClienteLogisticaCatalogoTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.mapa = Path(self.tmp.name) / "mapa.csv"
        with self.mapa.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["sku_comercial", "id_producto_logistica", "descripcion_logistica"])
            w.writeheader()
            w.writerows([
                {"sku_comercial": "SKU-A", "id_producto_logistica": "9001", "descripcion_logistica": "GUANTE T8"},
                {"sku_comercial": "SKU-B", "id_producto_logistica": "9001", "descripcion_logistica": "GUANTE T9"},
            ])

    def tearDown(self):
        self.tmp.cleanup()

    def test_consulta_envia_codigo_y_descripcion_y_valida_variante(self):
        llamadas = []

        def transporte(metodo, ruta, datos):
            llamadas.append((metodo, ruta))
            query = parse_qs(urlsplit(ruta).query)
            articulo = query["articulo"][0]
            return {"resumen": {"Artículo": articulo, "Disponible": 4, "Pedido": 1}}

        cliente = logistica_directa.ClienteLogistica("http://logistica", mapa_path=str(self.mapa), transporte=transporte)
        self.assertEqual(cliente.disponibilidad("SKU-A", 1), 4)
        self.assertEqual(parse_qs(urlsplit(llamadas[0][1]).query)["articulo"], ["9001 GUANTE T8"])

        incorrecto = logistica_directa.ClienteLogistica("http://logistica", mapa_path=str(self.mapa),
            transporte=lambda metodo, ruta, datos: {"resumen": {"Artículo": "9001 GUANTE T9", "Disponible": 4}})
        self.assertIsNone(incorrecto.disponibilidad("SKU-A", 1))

    def test_catalogo_consulta_todo_una_vez_cachea_y_permite_actualizar(self):
        llamadas = []

        def transporte(metodo, ruta, datos):
            llamadas.append((metodo, ruta))
            if ruta == "/api/estado":
                return {"productos": 166}
            articulo = parse_qs(urlsplit(ruta).query)["articulo"][0]
            return {"resumen": {"Artículo": articulo, "Disponible": 8, "Pedido": 1}}

        cliente = logistica_directa.ClienteLogistica("http://logistica", mapa_path=str(self.mapa), transporte=transporte)
        productos = [{"sku": "SKU-A"}, {"sku": "SKU-B"}]
        primera = cliente.consultar_catalogo(productos)
        self.assertEqual(len(llamadas), 3)  # una salud + dos artículos
        self.assertEqual(primera["SKU-A"]["disponible"], 8)
        segunda = cliente.consultar_catalogo(productos)
        self.assertEqual(len(llamadas), 3)
        self.assertTrue(segunda["SKU-A"]["cache"])
        cliente.consultar_catalogo(productos, refrescar=True)
        self.assertEqual(len(llamadas), 6)

    def test_modo_catalogo_logistica_siembra_166_productos_con_precios_y_stock_sinteticos(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = conectar(str(Path(tmp) / "test.db"))
            try:
                inicializar(conn)
                sembrar(conn, password="test", modo="logistica_demo")
                self.assertEqual(conn.execute("SELECT COUNT(*) n FROM productos").fetchone()["n"], 166)
                self.assertEqual(conn.execute("SELECT COUNT(*) n FROM productos WHERE precio_lista IS NOT NULL AND sintetico=1").fetchone()["n"], 166)
                self.assertEqual(conn.execute("SELECT COUNT(*) n FROM stock WHERE sintetico=1").fetchone()["n"], 166)
            finally:
                conn.close()


class CatalogoInternoConLogisticaTests(Web):
    def test_asesor_ve_disponibilidad_logistica_y_cliente_no_ve_saldos(self):
        producto = self.sql("SELECT sku,codigo_fuente,descripcion FROM productos WHERE sku='GNL26-T8'")[0]
        adapter = self.app.extensions["logistica_directa"]
        adapter.url = "http://logistica"
        adapter.mapa_path = Path(self.dir) / "mapa_web.csv"
        with adapter.mapa_path.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["sku_comercial", "id_producto_logistica", "descripcion_logistica"])
            w.writeheader()
            w.writerow({"sku_comercial": producto["sku"], "id_producto_logistica": "1001",
                        "descripcion_logistica": producto["descripcion"]})
        adapter._mapa = None
        llamadas = []
        def transporte(metodo, ruta, datos):
            llamadas.append(ruta)
            return ({"productos": 166} if ruta == "/api/estado" else
                    {"resumen": {"Artículo": f"1001 {producto['descripcion']}", "Disponible": 6, "Pedido": 1}})
        adapter.transporte = transporte

        asesor = self.app.test_client()
        self.login(ASESOR_EMAIL, c=asesor)
        html = asesor.get("/copiloto/catalogo?q=GNL26-T8").get_data(as_text=True)
        self.assertEqual(len(llamadas), 2)
        self.assertEqual(adapter._cache_stock[producto["sku"]]["valor"]["disponible"], 6)
        self.assertIn("Disponible en Logística", html)
        self.assertRegex(html, r"<strong>6(?:\.0)?</strong> unidades")

        cliente = self.app.test_client()
        self.login("cliente1@demo.pe", c=cliente)
        catalogo_cliente = cliente.get("/catalogo").get_data(as_text=True)
        self.assertNotIn("6</strong> unidades", catalogo_cliente)


if __name__ == "__main__":
    unittest.main()
