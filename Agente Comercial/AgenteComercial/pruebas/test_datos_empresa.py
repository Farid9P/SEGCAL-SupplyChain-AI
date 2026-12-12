"""Carga de catálogo empresarial: maestro de productos y stock de prueba."""
import csv
import tempfile
import unittest
from pathlib import Path

from app import config, motor_reglas as mr
from app.db import conectar, inicializar
from app.seed import sembrar


class TestCargaCatalogoEmpresa(unittest.TestCase):
    def setUp(self):
        self.temporal = tempfile.TemporaryDirectory()
        self.ruta_original = config.CATALOGO_EMPRESA_PATH
        config.CATALOGO_EMPRESA_PATH = Path(self.temporal.name) / "catalogo.csv"
        columnas = ["sku", "codigo_fuente", "descripcion", "categoria", "talla", "unidad",
                    "costo", "precio_lista", "producto_sintetico", "stock", "stock_minimo", "stock_sintetico"]
        filas = [
            {"sku": "PROD-1-V01", "codigo_fuente": "PROD-1", "descripcion": "Producto prueba talla M",
             "categoria": "Prueba", "talla": "M", "unidad": "", "costo": "", "precio_lista": "",
             "producto_sintetico": "0", "stock": "4", "stock_minimo": "1", "stock_sintetico": "1"},
            {"sku": "PROD-2", "codigo_fuente": "PROD-2", "descripcion": "Producto prueba talla L",
             "categoria": "Prueba", "talla": "L", "unidad": "", "costo": "", "precio_lista": "",
             "producto_sintetico": "0", "stock": "0", "stock_minimo": "0", "stock_sintetico": "1"},
        ]
        with config.CATALOGO_EMPRESA_PATH.open("w", newline="", encoding="utf-8") as archivo:
            escritor = csv.DictWriter(archivo, fieldnames=columnas)
            escritor.writeheader()
            escritor.writerows(filas)
        self.con = conectar(":memory:")
        inicializar(self.con)
        sembrar(self.con, password="ClavePrueba-123", modo="empresa")

    def tearDown(self):
        self.con.close()
        config.CATALOGO_EMPRESA_PATH = self.ruta_original
        self.temporal.cleanup()

    def test_carga_codigos_producto_y_stock_ficticio_sin_precios(self):
        filas = self.con.execute(
            "SELECT p.sku,p.codigo_fuente,p.sintetico,p.costo,p.precio_lista,s.fisico,s.sintetico AS stock_sintetico "
            "FROM productos p JOIN stock s ON s.producto_id=p.id ORDER BY p.sku"
        ).fetchall()
        self.assertEqual(len(filas), 2)
        self.assertEqual(filas[0]["codigo_fuente"], "PROD-1")
        self.assertEqual(filas[0]["sintetico"], 0)
        self.assertIsNone(filas[0]["costo"])
        self.assertIsNone(filas[0]["precio_lista"])
        self.assertEqual(filas[0]["stock_sintetico"], 1)

    def test_solicitud_de_producto_sin_precio_se_escala_y_no_crea_cotizacion(self):
        cliente_id = self.con.execute("SELECT id FROM clientes LIMIT 1").fetchone()["id"]
        resultado = mr.crear_cotizacion(self.con, cliente_id, [{"sku": "PROD-1-V01", "cantidad": 3}])
        self.assertEqual(resultado["estado"], "ESCALADO")
        self.assertEqual(resultado["tipo"], "PRECIO_PENDIENTE")
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM cotizaciones").fetchone()[0], 0)


class TestCatalogoSinteticoCompleto(unittest.TestCase):
    def setUp(self):
        self.con = conectar(":memory:")
        inicializar(self.con)
        sembrar(self.con, password="ClavePrueba-123", modo="demo_completo")

    def tearDown(self):
        self.con.close()

    def test_catalogo_completo_tiene_192_productos_con_precio_y_stock_de_prueba(self):
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM productos").fetchone()[0], 192)
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM productos WHERE precio_lista IS NOT NULL").fetchone()[0], 192)
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM stock WHERE sintetico=1").fetchone()[0], 192)
        estimados = self.con.execute(
            "SELECT costo,precio_lista FROM productos WHERE sku='B86025321'"
        ).fetchone()
        self.assertIsNone(estimados["costo"])
        self.assertEqual(estimados["precio_lista"], 26.57)

    def test_catalogo_completo_se_siembra_idempotente(self):
        sembrar(self.con, password="ClavePrueba-123", modo="demo_completo")
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM productos").fetchone()[0], 192)


if __name__ == "__main__":
    unittest.main()
