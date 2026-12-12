"""Pruebas de la Fase 3: inventario híbrido, cotizaciones y medios de pago."""
import tempfile
import unittest
from pathlib import Path

from app import inventario, motor_reglas as mr
from app.db import SCHEMA, conectar, inicializar
from app.seed import sembrar
from pruebas.test_motor import Base, T0


class InventarioHibridoTests(Base):
    def test_sin_orquestador_usa_sqlite_local(self):
        proveedor = inventario.InventarioHibrido()
        r = mr.consultar_stock(self.c, "GNL26-T8", proveedor)
        self.assertEqual((r["disponible"], r["fuente"]), (20, "sqlite"))

    def test_falla_del_orquestador_activa_fallback_sqlite(self):
        def desconectado(_sku):
            raise ConnectionError("sin servicio")
        proveedor = inventario.InventarioHibrido(transporte=desconectado)
        r = mr.consultar_stock(self.c, "GNL26-T8", proveedor)
        self.assertEqual((r["disponible"], r["fuente"]), (20, "sqlite"))

    def test_disponibilidad_remota_se_valida_y_no_supera_reserva_local(self):
        proveedor = inventario.InventarioHibrido(
            transporte=lambda sku: {"sku": sku, "cantidad_disponible": 3})
        r = mr.consultar_stock(self.c, "GNL26-T8", proveedor)
        self.assertEqual((r["disponible"], r["fuente"]), (3, "orquestador"))
        proveedor_invalido = inventario.InventarioHibrido(
            transporte=lambda sku: {"sku": "OTRO-SKU", "cantidad_disponible": 999})
        invalido = mr.consultar_stock(self.c, "GNL26-T8", proveedor_invalido)
        self.assertEqual((invalido["disponible"], invalido["fuente"]), (20, "sqlite"))

    def test_motor_registra_faltante_usando_la_disponibilidad_remota(self):
        cot = self.cotizar([{"sku": "GNL26-T8", "cantidad": 5}])
        proveedor = inventario.InventarioHibrido(
            transporte=lambda sku: {"sku": sku, "cantidad_disponible": 2})
        oc = [{"sku": l["sku"], "cantidad": l["cantidad"], "precio_unitario": l["precio_unitario"]}
              for l in cot["lineas"]]
        r = mr.registrar_oc(self.c, self.cli1, cot["cotizacion_id"], "OC-REMOTA", oc,
                            ahora=T0, medio_pago="TARJETA", inventario=proveedor)
        self.assertEqual(r["estado"], "ALTERNATIVA_PENDIENTE")
        import json
        ev = json.loads(self.c.execute("SELECT evidencia FROM escalamientos WHERE tipo='FALTANTE'").fetchone()["evidencia"])
        self.assertEqual(ev["lineas"][0], {"sku": "GNL26-T8", "pedido": 5, "disponible": 2, "faltante": 3})


class MultiplesCotizacionesYPagoTests(Base):
    def test_confirmar_una_cotizacion_expira_las_otras_vigentes(self):
        primera = self.cotizar([{"sku": "CASCO-B", "cantidad": 1}])
        segunda = self.cotizar([{"sku": "GNL26-T8", "cantidad": 2}])
        # Una OC que no coincide no archiva cotizaciones.
        mala = self.oc(primera, "OC-MAL-PREVIA", items=[])
        self.assertEqual(mala["motivo"], "OC_NO_COINCIDE")
        self.assertEqual(mr.obtener_cotizacion(self.c, primera["cotizacion_id"], self.cli1)["estado"], "VIGENTE")
        self.assertEqual(mr.obtener_cotizacion(self.c, segunda["cotizacion_id"], self.cli1)["estado"], "VIGENTE")

        r = self.oc(segunda, "OC-CONFIRMA")
        self.assertEqual(r["estado"], "ACEPTADO")
        self.assertEqual(mr.obtener_cotizacion(self.c, segunda["cotizacion_id"], self.cli1)["estado"], "CONVERTIDA")
        self.assertEqual(mr.obtener_cotizacion(self.c, primera["cotizacion_id"], self.cli1)["estado"], "EXPIRADA")
        self.assertEqual(self.oc(primera, "OC-EXPIRADA")["motivo"], "COTIZACION_EXPIRADA")
        self.assertEqual(len(self.bitacora("EXPIRAR_COTIZACION")), 1)

    def test_tarjeta_efectivo_y_credito_sujeto_a_aprobacion(self):
        for medio in ("TARJETA", "EFECTIVO"):
            cot = self.cotizar([{"sku": "CASCO-B", "cantidad": 1}])
            items = [{"sku": l["sku"], "cantidad": l["cantidad"], "precio_unitario": l["precio_unitario"]}
                     for l in cot["lineas"]]
            r = mr.registrar_oc(self.c, self.cli1, cot["cotizacion_id"], f"OC-{medio}", items,
                                ahora=T0, medio_pago=medio)
            self.assertEqual((r["estado"], r["medio_pago"]), ("ACEPTADO", medio))

        cot = self.cotizar([{"sku": "GNL26-T8", "cantidad": 1}])
        items = [{"sku": l["sku"], "cantidad": l["cantidad"], "precio_unitario": l["precio_unitario"]}
                 for l in cot["lineas"]]
        r = mr.registrar_oc(self.c, self.cli1, cot["cotizacion_id"], "OC-CREDITO-SIN-APROBAR", items,
                            ahora=T0, medio_pago="CREDITO_30")
        self.assertEqual(r["motivo"], "CREDITO_REQUIERE_APROBACION")
        self.assertEqual(self.c.execute("SELECT COUNT(*) n FROM pedidos WHERE oc_ref='OC-CREDITO-SIN-APROBAR'").fetchone()["n"], 0)
        sin_pago = mr.registrar_oc(self.c, self.cli1, cot["cotizacion_id"], "OC-SIN-PAGO", items,
                                   ahora=T0)
        self.assertEqual(sin_pago["motivo"], "MEDIO_PAGO_INVALIDO")

    def test_credito_aprobado_se_registra_con_el_plazo_aprobado(self):
        cot = self.cotizar([{"sku": "GNL26-T8", "cantidad": 1}])
        esc = mr.solicitar_credito(self.c, self.cli1, cot["cotizacion_id"], 30, T0)["escalamiento_id"]
        decision = mr.resolver_escalamiento(self.c, esc, self.trab, "APROBAR", "condición demo", {"dias": 30}, T0)
        nueva = mr.obtener_cotizacion(self.c, decision["nueva_cotizacion_id"], self.cli1)
        items = [{"sku": l["sku"], "cantidad": l["cantidad"], "precio_unitario": l["precio_unitario"]}
                 for l in nueva["lineas"]]
        pedido = mr.registrar_oc(self.c, self.cli1, nueva["cotizacion_id"], "OC-CREDITO-OK", items,
                                 ahora=T0, medio_pago="CREDITO_30")
        self.assertEqual((pedido["estado"], pedido["medio_pago"]), ("ACEPTADO", "CREDITO_30"))


class MigracionFase3Tests(unittest.TestCase):
    def test_base_anterior_migra_sin_perder_lineas_ni_integridad_referencial(self):
        esquema_anterior = SCHEMA.replace("'VIGENTE','VENCIDA','SUPERSEDIDA','CONVERTIDA','EXPIRADA'",
                                          "'VIGENTE','VENCIDA','SUPERSEDIDA','CONVERTIDA'")
        esquema_anterior = esquema_anterior.replace(
            "    medio_pago TEXT NOT NULL DEFAULT 'PENDIENTE' CHECK (medio_pago IN ('TARJETA','EFECTIVO','CREDITO_15','CREDITO_30','PENDIENTE')),\n", "")
        with tempfile.TemporaryDirectory() as carpeta:
            path = str(Path(carpeta) / "anterior.db")
            conn = conectar(path)
            conn.executescript(esquema_anterior)
            sembrar(conn, password="prueba")
            cliente = conn.execute(
                "SELECT c.id FROM clientes c JOIN usuarios u ON u.id=c.usuario_id WHERE u.email='cliente1@demo.pe'").fetchone()["id"]
            cot = mr.crear_cotizacion(conn, cliente, [{"sku": "CASCO-B", "cantidad": 2}], ahora=T0)
            conn.close()

            actualizada = conectar(path)
            inicializar(actualizada)
            self.assertEqual(actualizada.execute("SELECT estado FROM cotizaciones WHERE id=?", (cot["cotizacion_id"],)).fetchone()["estado"], "VIGENTE")
            self.assertEqual(actualizada.execute("SELECT COUNT(*) n FROM cotizacion_items WHERE cotizacion_id=?", (cot["cotizacion_id"],)).fetchone()["n"], 1)
            self.assertIn("medio_pago", {r["name"] for r in actualizada.execute("PRAGMA table_info(pedidos)")})
            self.assertEqual(actualizada.execute("PRAGMA foreign_key_check").fetchall(), [])
            actualizada.close()


if __name__ == "__main__":
    unittest.main()
