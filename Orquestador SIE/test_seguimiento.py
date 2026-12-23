"""El seguimiento se limita al pedido elegido y no modifica las decisiones."""
from unittest import TestCase
from unittest.mock import patch, Mock
import sqlite3
from app import crear_app
from seguimiento import referencia, seguimiento


class Seguimiento(TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE pedidos(id,codigo,oc_ref,creado,estado,cotizacion_id,cliente_id,fecha_entrega_real);
            CREATE TABLE cotizaciones(id,numero,version,cliente_id,creado);
            CREATE TABLE escalamientos(id,tipo,creado,evidencia,estado,pedido_id,cotizacion_id,cliente_id);
            CREATE TABLE bitacora(id,fecha,accion,resultado,objeto,actor);
        """)
        self.addCleanup(self.db.close)

    def test_acceso(self):
        cliente = crear_app(Mock(), {}, "demo").test_client()
        self.assertEqual(cliente.get("/api/pc4/seguimiento").status_code, 401)

    def test_referencia(self):
        self.assertEqual(referencia("OC 13","2026-01-01"), "2026-000013")
        self.assertIsNone(referencia("../otras","2026-01-01"))

    def test_vacio(self):
        with patch("seguimiento.abrir",return_value=self.db):
            self.assertEqual(seguimiento(None,Mock(),{},"demo"), {"opciones":[]})

    def test_aislamiento_y_caida(self):
        for n in (1,2):
            self.db.execute("INSERT INTO cotizaciones VALUES(?,?,1,1,'2026-01-01')",(n,"COT-"+str(n)))
            self.db.execute("INSERT INTO pedidos VALUES(?,?,?,'2026-01-01','ACEPTADO',?,1,NULL)",
                            (n,"PED-"+str(n),str(n),n))
        with patch("seguimiento.abrir",return_value=self.db), patch("seguimiento.logistica",side_effect=OSError), \
             patch("seguimiento.finanzas",side_effect=sqlite3.Error):
            resultado = seguimiento("p1",Mock(),{},"demo")
        self.assertEqual(len(resultado["avisos"]),2)
        self.assertEqual(resultado["control"],"Sin verificar")
        self.assertNotIn("COT-2",str(resultado["eventos"]))
        self.assertIn("COT-1",str(resultado["eventos"]))
