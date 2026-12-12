"""Pruebas del motor de reglas. Ejecutar:  python -m unittest pruebas.test_motor -v
Usan una base en memoria con datos SINTÉTICOS; no tocan data/agente.db ni internet."""
import json
import sqlite3
import unittest
from datetime import datetime, timedelta

from app import motor_reglas as mr
from app.db import conectar, inicializar
from app.seed import TRABAJADOR_EMAIL, sembrar
from app.seguridad import hashear, verificar

T0 = datetime(2026, 11, 10, 9, 0, 0)


class Base(unittest.TestCase):
    def setUp(self):
        self.c = conectar(":memory:")
        inicializar(self.c)
        sembrar(self.c, password="x")
        uid = lambda email: self.c.execute("SELECT id FROM usuarios WHERE email=?", (email,)).fetchone()["id"]
        self.trab = uid(TRABAJADOR_EMAIL)
        self.cli1 = self.c.execute("SELECT c.id FROM clientes c JOIN usuarios u ON u.id=c.usuario_id WHERE u.email='cliente1@demo.pe'").fetchone()["id"]
        self.cli2 = self.c.execute("SELECT c.id FROM clientes c JOIN usuarios u ON u.id=c.usuario_id WHERE u.email='cliente2@demo.pe'").fetchone()["id"]
        self.usuario_cli1 = uid("cliente1@demo.pe")

    # utilidades
    def cotizar(self, items, cliente=None, t=T0):
        return mr.crear_cotizacion(self.c, cliente or self.cli1, items, t)

    def oc(self, cot, ref="OC-1", cliente=None, t=T0, items=None):
        items = items if items is not None else [
            {"sku": l["sku"], "cantidad": l["cantidad"], "precio_unitario": l["precio_unitario"]} for l in cot["lineas"]]
        return mr.registrar_oc(self.c, cliente or self.cli1, cot["cotizacion_id"], ref, items, t,
                               medio_pago="EFECTIVO")

    def stock(self, sku):
        f = self.c.execute("SELECT s.fisico, s.separado FROM stock s JOIN productos p ON p.id=s.producto_id WHERE p.sku=?", (sku,)).fetchone()
        return f["fisico"], f["separado"]

    def bitacora(self, accion):
        return self.c.execute("SELECT * FROM bitacora WHERE accion=?", (accion,)).fetchall()


class TestPreciosYCatalogo(Base):
    def test_precio_es_costo_mas_15_por_ciento(self):
        self.assertEqual(mr.precio_de_lista(17.00), 19.55)
        self.assertEqual(mr.precio_de_lista(0.90), 1.04)       # 1.035 -> mitad hacia arriba
        f = self.c.execute("SELECT costo, precio_lista FROM productos WHERE sku='MANGA-DRILL'").fetchone()
        self.assertEqual(f["precio_lista"], mr.precio_de_lista(f["costo"]))

    def test_catalogo_nunca_expone_costo(self):
        cat = mr.listar_catalogo(self.c)
        self.assertEqual(len(cat), 26)
        self.assertTrue(all("costo" not in p for p in cat))
        self.assertTrue(all("costo" not in l for l in self.cotizar([{"sku": "CASCO-B", "cantidad": 1}])["lineas"]))

    def test_busqueda_como_la_escribe_una_persona(self):
        sku = lambda q: [p["sku"] for p in mr.listar_catalogo(self.c, q)]
        self.assertEqual(sku("guante nitrilo"), sku("NITRILO guante"))               # cualquier orden
        self.assertEqual(len(sku("guante nitrilo")), 6)
        self.assertEqual(sku("guantes de kevlar"), ["GKEV-L", "GKEV-M"])              # plural y palabra de relleno
        self.assertEqual(sku("respiradores para ácidos"), ["RESP-2V"])               # tildes y plural
        self.assertEqual(sku("BOTAS t40"), ["BOTA-PVC-40"])
        self.assertEqual(sku("de la"), [])                                            # solo relleno: no es una búsqueda
        self.assertEqual(len(sku("")), 26)
        self.assertEqual(len(sku(None)), 26)

    def test_busqueda_segura(self):
        self.assertGreater(len(mr.listar_catalogo(self.c, "guante")), 5)
        self.assertEqual(mr.listar_catalogo(self.c, "'; DROP TABLE productos;--"), [])
        self.assertEqual(len(mr.listar_catalogo(self.c, "%")), 0)   # el comodín se escapa
        self.assertTrue(self.c.execute("SELECT COUNT(*) n FROM productos").fetchone()["n"] > 0)


class TestCotizacion(Base):
    def test_editar_cotizacion_crea_version_y_conserva_historial(self):
        original = self.cotizar([{"sku":"CASCO-B", "cantidad":2}])
        nueva = mr.editar_cotizacion(self.c, self.cli1, original["cotizacion_id"],
            [{"sku":"CASCO-B", "cantidad":3}, {"sku":"LENTE-CLARO", "cantidad":1}], T0 + timedelta(hours=1))
        self.assertTrue(nueva["ok"])
        self.assertEqual(nueva["codigo"], "COT-0001-v2")
        self.assertEqual([x["cantidad"] for x in nueva["lineas"]], [3, 1])
        self.assertEqual([x["estado"] for x in mr.versiones_cotizacion(self.c, "COT-0001", self.cli1)],
                         ["VIGENTE", "SUPERSEDIDA"])

    def test_edicion_no_permite_cotizacion_de_otro_cliente_ni_pedido_existente(self):
        c = self.cotizar([{"sku":"CASCO-B", "cantidad":2}])
        otro = mr.editar_cotizacion(self.c, self.cli2, c["cotizacion_id"], [{"sku":"CASCO-B", "cantidad":1}], T0)
        self.assertEqual(otro["motivo"], "COTIZACION_NO_ENCONTRADA")
        self.oc(c)
        usada = mr.editar_cotizacion(self.c, self.cli1, c["cotizacion_id"], [{"sku":"CASCO-B", "cantidad":1}], T0)
        self.assertEqual(usada["motivo"], "COTIZACION_NO_VIGENTE")

    def test_cotizacion_normal_precio_lista_vigencia_7_dias_sin_reservar(self):
        r = self.cotizar([{"sku": "gnl18-t8", "cantidad": 5}])        # minúsculas: se normaliza
        self.assertTrue(r["ok"])
        self.assertEqual(r["estado"], "VIGENTE")
        self.assertEqual(r["lineas"][0]["precio_unitario"], 19.55)
        self.assertEqual(r["total"], 97.75)
        self.assertEqual(r["descuento_pct"], 0)
        self.assertEqual(r["condicion_pago"], "contado")
        self.assertFalse(r["igv_incluido"])
        self.assertEqual(r["vigente_hasta"], (T0 + timedelta(days=7)).isoformat(timespec="seconds"))
        self.assertEqual(self.stock("GNL18-T8"), (40, 0))              # cotizar NO separa stock

    def test_items_duplicados_se_suman(self):
        r = self.cotizar([{"sku": "CASCO-B", "cantidad": 2}, {"sku": "CASCO-B", "cantidad": 3}])
        self.assertEqual(r["lineas"][0]["cantidad"], 5)

    def test_cantidades_invalidas(self):
        for mala in (0, -1, 2.5, "5", None, True, [1]):
            r = self.cotizar([{"sku": "CASCO-B", "cantidad": mala}])
            self.assertFalse(r["ok"], f"debió rechazar {mala!r}")
            self.assertEqual(r["motivo"], "ITEMS_INVALIDOS")

    def test_producto_inexistente_y_entradas_basura(self):
        self.assertEqual(self.cotizar([{"sku": "NO-EXISTE", "cantidad": 1}])["errores"][0]["codigo"], "PRODUCTO_NO_ENCONTRADO")
        for basura in ([], None, "guantes", [{}], [{"sku": "", "cantidad": 1}], [{"sku": 5, "cantidad": 1}]):
            self.assertFalse(self.cotizar(basura)["ok"])
        self.assertEqual(self.c.execute("SELECT COUNT(*) n FROM cotizaciones").fetchone()["n"], 0)

    def test_una_linea_mala_invalida_toda_la_cotizacion(self):
        r = self.cotizar([{"sku": "CASCO-B", "cantidad": 1}, {"sku": "NO-EXISTE", "cantidad": 1}])
        self.assertFalse(r["ok"])
        self.assertEqual(self.c.execute("SELECT COUNT(*) n FROM cotizaciones").fetchone()["n"], 0)

    def test_cantidad_inusual_escala_y_no_cotiza(self):
        r = self.cotizar([{"sku": "TAPON-NYL", "cantidad": 501}])
        self.assertEqual((r["ok"], r["estado"], r["tipo"]), (False, "ESCALADO", "CANTIDAD_INUSUAL"))
        self.assertEqual(self.c.execute("SELECT COUNT(*) n FROM cotizaciones").fetchone()["n"], 0)
        # límite exacto: 500 sí pasa
        self.assertTrue(self.cotizar([{"sku": "TAPON-NYL", "cantidad": 500}])["ok"])

    def test_aprobar_cantidad_inusual_crea_cotizacion_al_cliente_original(self):
        esc = self.cotizar([{"sku": "TAPON-NYL", "cantidad": 800}])["escalamiento_id"]
        r = mr.resolver_escalamiento(self.c, esc, self.trab, "APROBAR", "ok", ahora=T0)
        self.assertTrue(r["ok"])
        cot = mr.obtener_cotizacion(self.c, r["cotizacion_id"], self.cli1)
        self.assertEqual(cot["lineas"][0]["cantidad"], 800)
        self.assertIsNone(mr.obtener_cotizacion(self.c, r["cotizacion_id"], self.cli2))


class TestVigencia(Base):
    def test_vence_despues_de_7_dias(self):
        cot = self.cotizar([{"sku": "CASCO-B", "cantidad": 2}])
        # justo dentro del plazo: aún sirve
        dentro = mr.listar_cotizaciones(self.c, self.cli1, T0 + timedelta(days=6, hours=23))
        self.assertEqual(dentro[0]["estado"], "VIGENTE")
        r = self.oc(cot, t=T0 + timedelta(days=7, seconds=1))
        self.assertEqual((r["ok"], r["motivo"]), (False, "COTIZACION_VENCIDA"))
        self.assertEqual(mr.obtener_cotizacion(self.c, cot["cotizacion_id"], self.cli1)["estado"], "VENCIDA")
        self.assertEqual(self.stock("CASCO-B"), (50, 0))
        self.assertTrue(self.bitacora("VENCER_COTIZACION"))

    def test_oc_dentro_de_vigencia_funciona(self):
        cot = self.cotizar([{"sku": "CASCO-B", "cantidad": 2}])
        self.assertEqual(self.oc(cot, t=T0 + timedelta(days=6, hours=23))["estado"], "ACEPTADO")


class TestOrdenDeCompra(Base):
    def test_caso_normal_acepta_y_separa(self):
        cot = self.cotizar([{"sku": "GNL26-T8", "cantidad": 5}])
        r = self.oc(cot, "OC-100")
        self.assertEqual((r["ok"], r["estado"]), (True, "ACEPTADO"))
        self.assertEqual(r["lineas"][0]["separado"], 5)
        self.assertEqual(self.stock("GNL26-T8"), (20, 5))
        self.assertEqual(mr.consultar_stock(self.c, "GNL26-T8")["disponible"], 15)
        self.assertEqual(mr.obtener_cotizacion(self.c, cot["cotizacion_id"], self.cli1)["estado"], "CONVERTIDA")

    def test_oc_duplicada_no_separa_dos_veces(self):
        cot1 = self.cotizar([{"sku": "GNL26-T8", "cantidad": 5}])
        cot2 = self.cotizar([{"sku": "GNL26-T8", "cantidad": 5}])
        self.assertEqual(self.oc(cot1, "OC-777")["estado"], "ACEPTADO")
        r = self.oc(cot2, "OC-777")
        self.assertEqual((r["ok"], r["motivo"]), (False, "OC_DUPLICADA"))
        self.assertEqual(self.stock("GNL26-T8"), (20, 5))

    def test_misma_cotizacion_no_se_usa_dos_veces(self):
        cot = self.cotizar([{"sku": "CASCO-B", "cantidad": 2}])
        self.oc(cot, "OC-A")
        r = self.oc(cot, "OC-B")
        self.assertEqual(r["motivo"], "COTIZACION_YA_USADA")
        self.assertEqual(self.stock("CASCO-B"), (50, 2))

    def test_oc_que_no_coincide_se_rechaza_y_escala(self):
        cot = self.cotizar([{"sku": "CASCO-B", "cantidad": 2}])
        casos = {
            "CANTIDAD_DIFERENTE": [{"sku": "CASCO-B", "cantidad": 3, "precio_unitario": cot["lineas"][0]["precio_unitario"]}],
            "PRECIO_DIFERENTE": [{"sku": "CASCO-B", "cantidad": 2, "precio_unitario": 10.0}],
            "NO_COTIZADO": [{"sku": "CASCO-B", "cantidad": 2, "precio_unitario": cot["lineas"][0]["precio_unitario"]},
                            {"sku": "CASCO-A", "cantidad": 1, "precio_unitario": 28.52}],
            "FALTA_EN_OC": [],
        }
        for i, (codigo, items) in enumerate(casos.items()):
            r = self.oc(cot, f"OC-X{i}", items=items)
            self.assertEqual((r["ok"], r["motivo"]), (False, "OC_NO_COINCIDE"), codigo)
            self.assertIn(codigo, [d["codigo"] for d in r["diferencias"]])
        self.assertEqual(self.c.execute("SELECT COUNT(*) n FROM pedidos").fetchone()["n"], 0)
        self.assertEqual(self.stock("CASCO-B"), (50, 0))
        self.assertEqual(mr.obtener_cotizacion(self.c, cot["cotizacion_id"], self.cli1)["estado"], "VIGENTE")
        self.assertEqual(self.c.execute("SELECT COUNT(*) n FROM escalamientos WHERE tipo='OC_NO_COINCIDE'").fetchone()["n"], 4)

    def test_oc_ref_invalida(self):
        cot = self.cotizar([{"sku": "CASCO-B", "cantidad": 1}])
        for ref in ("", "   ", None, "X" * 41, 123):
            self.assertEqual(self.oc(cot, ref)["motivo"], "OC_REF_INVALIDA")


class TestAislamiento(Base):
    def test_un_cliente_no_ve_ni_usa_lo_del_otro(self):
        cot = self.cotizar([{"sku": "CASCO-B", "cantidad": 2}], cliente=self.cli1)
        self.oc(cot, "OC-1")
        self.assertEqual(mr.listar_cotizaciones(self.c, self.cli2), [])
        self.assertEqual(mr.listar_pedidos(self.c, self.cli2), [])
        self.assertIsNone(mr.obtener_cotizacion(self.c, cot["cotizacion_id"], self.cli2))
        # el cliente 2 intenta usar la cotización del 1: misma respuesta que si no existiera
        r = mr.registrar_oc(self.c, self.cli2, cot["cotizacion_id"], "OC-ROBO", [], T0)
        self.assertEqual(r["motivo"], "COTIZACION_NO_ENCONTRADA")
        self.assertEqual(mr.solicitar_descuento(self.c, self.cli2, cot["cotizacion_id"], 30, T0)["motivo"], "COTIZACION_NO_ENCONTRADA")
        inexistente = mr.registrar_oc(self.c, self.cli2, 99999, "OC-Z", [], T0)
        self.assertEqual(r["motivo"], inexistente["motivo"])


class TestDescuentoYCredito(Base):
    def setUp(self):
        super().setUp()
        self.cot = self.cotizar([{"sku": "GNL18-T8", "cantidad": 10}])

    def test_pedir_descuento_solo_escala_y_no_cambia_el_precio(self):
        r = mr.solicitar_descuento(self.c, self.cli1, self.cot["cotizacion_id"], 30, T0)
        self.assertEqual((r["ok"], r["estado"], r["tipo"]), (False, "ESCALADO", "DESCUENTO"))
        cot = mr.obtener_cotizacion(self.c, self.cot["cotizacion_id"], self.cli1)
        self.assertEqual((cot["descuento_pct"], cot["total"]), (0, 195.5))

    def test_solicitud_repetida_es_idempotente(self):
        a = mr.solicitar_descuento(self.c, self.cli1, self.cot["cotizacion_id"], 30, T0)
        b = mr.solicitar_descuento(self.c, self.cli1, self.cot["cotizacion_id"], 20, T0)
        self.assertEqual(a["escalamiento_id"], b["escalamiento_id"])
        self.assertTrue(b["ya_existia"])
        self.assertEqual(self.c.execute("SELECT COUNT(*) n FROM escalamientos WHERE tipo='DESCUENTO'").fetchone()["n"], 1)

    def test_porcentajes_absurdos(self):
        for p in (0, -5, 101, "30", None, True):
            self.assertEqual(mr.solicitar_descuento(self.c, self.cli1, self.cot["cotizacion_id"], p, T0)["motivo"], "PORCENTAJE_INVALIDO")

    def test_trabajador_aprueba_descuento_genera_version_2(self):
        esc = mr.solicitar_descuento(self.c, self.cli1, self.cot["cotizacion_id"], 30, T0)["escalamiento_id"]
        r = mr.resolver_escalamiento(self.c, esc, self.trab, "APROBAR", "cliente frecuente", {"pct": 5}, T0)
        self.assertTrue(r["ok"])
        v2 = mr.obtener_cotizacion(self.c, r["nueva_cotizacion_id"], self.cli1)
        self.assertEqual((v2["version"], v2["estado"], v2["descuento_pct"], v2["total"]), (2, "VIGENTE", 5.0, 185.73))
        self.assertEqual(v2["numero"], self.cot["numero"])
        self.assertEqual(mr.obtener_cotizacion(self.c, self.cot["cotizacion_id"], self.cli1)["estado"], "SUPERSEDIDA")
        # aceptar la versión vieja ya no se puede; la nueva sí
        self.assertEqual(self.oc(self.cot, "OC-V1")["motivo"], "VERSION_NO_VIGENTE")
        self.assertEqual(self.oc(v2, "OC-V2")["estado"], "ACEPTADO")

    def test_descuento_sobre_el_tope_no_se_puede_aprobar(self):
        esc = mr.solicitar_descuento(self.c, self.cli1, self.cot["cotizacion_id"], 30, T0)["escalamiento_id"]
        for pct in (11, 30, 0, -1, "5"):
            r = mr.resolver_escalamiento(self.c, esc, self.trab, "APROBAR", "", {"pct": pct}, T0)
            self.assertEqual(r["motivo"], "PORCENTAJE_FUERA_DE_TOPE")
        self.assertEqual(self.c.execute("SELECT estado FROM escalamientos WHERE id=?", (esc,)).fetchone()["estado"], "ABIERTO")

    def test_credito_aprobado_solo_en_dias_permitidos(self):
        esc = mr.solicitar_credito(self.c, self.cli1, self.cot["cotizacion_id"], 45, T0)["escalamiento_id"]
        self.assertEqual(mr.resolver_escalamiento(self.c, esc, self.trab, "APROBAR", "", {"dias": 45}, T0)["motivo"], "DIAS_NO_PERMITIDOS")
        r = mr.resolver_escalamiento(self.c, esc, self.trab, "APROBAR", "", {"dias": 15}, T0)
        v2 = mr.obtener_cotizacion(self.c, r["nueva_cotizacion_id"], self.cli1)
        self.assertEqual((v2["condicion_pago"], v2["dias_credito"], v2["version"]), ("credito", 15, 2))

    def test_descuento_y_credito_se_acumulan_en_versiones(self):
        e1 = mr.solicitar_descuento(self.c, self.cli1, self.cot["cotizacion_id"], 5, T0)["escalamiento_id"]
        v2 = mr.resolver_escalamiento(self.c, e1, self.trab, "APROBAR", "", {"pct": 5}, T0)["nueva_cotizacion_id"]
        e2 = mr.solicitar_credito(self.c, self.cli1, v2, 30, T0)["escalamiento_id"]
        v3 = mr.obtener_cotizacion(self.c, mr.resolver_escalamiento(self.c, e2, self.trab, "APROBAR", "", {"dias": 30}, T0)["nueva_cotizacion_id"], self.cli1)
        self.assertEqual((v3["version"], v3["descuento_pct"], v3["condicion_pago"], v3["dias_credito"]), (3, 5.0, "credito", 30))

    def test_no_se_aprueba_sobre_cotizacion_vencida(self):
        esc = mr.solicitar_descuento(self.c, self.cli1, self.cot["cotizacion_id"], 5, T0)["escalamiento_id"]
        r = mr.resolver_escalamiento(self.c, esc, self.trab, "APROBAR", "", {"pct": 5}, T0 + timedelta(days=8))
        self.assertEqual(r["motivo"], "COTIZACION_NO_VIGENTE")

    def test_rechazar_exige_nota(self):
        esc = mr.solicitar_descuento(self.c, self.cli1, self.cot["cotizacion_id"], 30, T0)["escalamiento_id"]
        self.assertEqual(mr.resolver_escalamiento(self.c, esc, self.trab, "RECHAZAR", "  ", ahora=T0)["motivo"], "NOTA_OBLIGATORIA_AL_RECHAZAR")
        self.assertTrue(mr.resolver_escalamiento(self.c, esc, self.trab, "RECHAZAR", "fuera de política", ahora=T0)["ok"])
        self.assertEqual(mr.resolver_escalamiento(self.c, esc, self.trab, "RECHAZAR", "otra vez", ahora=T0)["motivo"], "YA_RESUELTO")

    def test_decision_no_permitida_para_el_tipo(self):
        esc = mr.solicitar_descuento(self.c, self.cli1, self.cot["cotizacion_id"], 5, T0)["escalamiento_id"]
        self.assertEqual(mr.resolver_escalamiento(self.c, esc, self.trab, "PROPONER_PARCIAL", "", ahora=T0)["motivo"], "DECISION_NO_PERMITIDA")


class TestFaltanteYEntregaParcial(Base):
    """Caso de excepción prioritaria: 6 mangas drill y solo 2 disponibles."""

    def setUp(self):
        super().setUp()
        self.cot = self.cotizar([{"sku": "MANGA-DRILL", "cantidad": 6}])
        self.r = self.oc(self.cot, "OC-MANGAS")

    def test_faltante_no_acepta_ni_separa_y_escala_con_evidencia(self):
        self.assertEqual((self.r["ok"], self.r["estado"]), (True, "ALTERNATIVA_PENDIENTE"))
        self.assertEqual(self.stock("MANGA-DRILL"), (2, 0))
        esc = self.c.execute("SELECT * FROM escalamientos WHERE id=?", (self.r["escalamiento_id"],)).fetchone()
        ev = json.loads(esc["evidencia"])
        self.assertEqual(esc["tipo"], "FALTANTE")
        self.assertEqual(ev["lineas"][0], {"sku": "MANGA-DRILL", "pedido": 6, "disponible": 2, "faltante": 4})
        self.assertEqual(ev["opcion_parcial"]["primera_entrega"], [{"sku": "MANGA-DRILL", "cantidad": 2}])
        self.assertEqual(ev["opcion_parcial"]["saldo"], [{"sku": "MANGA-DRILL", "cantidad": 4}])
        self.assertIsNone(ev["opcion_parcial"]["fecha_saldo"])          # el agente no inventa fechas

    def test_flujo_completo_parcial_y_saldo(self):
        esc = self.r["escalamiento_id"]
        self.assertTrue(mr.resolver_escalamiento(self.c, esc, self.trab, "PROPONER_PARCIAL", "ofrecer 2 ahora", ahora=T0)["ok"])
        ped = mr.listar_pedidos(self.c, self.cli1)[0]
        self.assertEqual(ped["estado"], "ALTERNATIVA_PROPUESTA")
        self.assertEqual(self.stock("MANGA-DRILL"), (2, 0))             # aún no se separa: falta aceptación del cliente
        ok = mr.responder_alternativa(self.c, self.cli1, ped["pedido_id"], True, T0)
        self.assertEqual(ok["estado"], "ACEPTADO_PARCIAL")
        self.assertEqual((ok["lineas"][0]["separado"], ok["lineas"][0]["faltante"]), (2, 4))
        self.assertEqual(self.stock("MANGA-DRILL"), (2, 2))
        # saldo sin reposición: no se puede completar
        self.assertEqual(mr.completar_saldo(self.c, self.trab, ped["pedido_id"], T0)["motivo"], "SALDO_NO_DISPONIBLE")
        mr.reponer_stock(self.c, self.trab, "MANGA-DRILL", 10, T0)
        fin = mr.completar_saldo(self.c, self.trab, ped["pedido_id"], T0)
        self.assertEqual(fin["estado"], "ACEPTADO")
        self.assertEqual(self.stock("MANGA-DRILL"), (12, 6))

    def test_cliente_rechaza_la_alternativa(self):
        mr.resolver_escalamiento(self.c, self.r["escalamiento_id"], self.trab, "PROPONER_PARCIAL", "", ahora=T0)
        r = mr.responder_alternativa(self.c, self.cli1, self.r["pedido_id"], False, T0)
        self.assertEqual(r["resultado"], "ALTERNATIVA_RECHAZADA")
        self.assertTrue(r["puede_ver_otra"])
        self.assertEqual(r["alternativas_rechazadas"], 1)
        self.assertEqual(self.stock("MANGA-DRILL"), (2, 0))

    def test_segunda_alternativa_y_decision_de_espera(self):
        mr.resolver_escalamiento(self.c, self.r["escalamiento_id"], self.trab, "PROPONER_PARCIAL", "", ahora=T0)
        mr.responder_alternativa(self.c, self.cli1, self.r["pedido_id"], False, T0)
        segunda = mr.solicitar_otra_alternativa(self.c, self.cli1, self.r["pedido_id"], T0)
        self.assertTrue(segunda["ok"])
        esc = segunda["escalamiento_id"]
        mismo_tipo = mr.resolver_escalamiento(self.c, esc, self.trab, "PROPONER_PARCIAL", "", ahora=T0)
        self.assertEqual(mismo_tipo["motivo"], "ALTERNATIVA_YA_RECHAZADA")
        ofrecida = mr.resolver_escalamiento(self.c, esc, self.trab, "PROPONER_ESPERA", "", ahora=T0)
        self.assertTrue(ofrecida["ok"])
        aceptada = mr.responder_alternativa(self.c, self.cli1, self.r["pedido_id"], True, T0)
        self.assertEqual(aceptada["resultado"], "ESPERA_REPOSICION")
        self.assertEqual(aceptada["estado"], "EN_VALIDACION")
        self.assertEqual(self.stock("MANGA-DRILL"), (2, 0))

    def test_cliente_puede_mantener_la_oc_en_espera_despues_de_rechazar(self):
        mr.resolver_escalamiento(self.c, self.r["escalamiento_id"], self.trab, "PROPONER_PARCIAL", "", ahora=T0)
        mr.responder_alternativa(self.c, self.cli1, self.r["pedido_id"], False, T0)
        r = mr.continuar_pedido_en_espera(self.c, self.cli1, self.r["pedido_id"], T0)
        self.assertEqual(r["resultado"], "ESPERA_REPOSICION")
        self.assertEqual(r["estado"], "EN_VALIDACION")
        self.assertEqual(r["motivo"], "ESPERA_REPOSICION")

    def test_cancelacion_configurable_con_ventana_y_liberacion_de_stock(self):
        cot = self.cotizar([{"sku": "CASCO-B", "cantidad": 2}])
        pedido = self.oc(cot, "OC-CANCELAR")
        anterior = (mr.config.CANCELACION_OC_HABILITADA, mr.config.CANCELACION_OC_PLAZO_HORAS)
        try:
            mr.config.CANCELACION_OC_HABILITADA = False
            self.assertEqual(mr.cancelar_pedido(self.c, self.cli1, pedido["pedido_id"], T0)["motivo"], "CANCELACION_DESHABILITADA")
            mr.config.CANCELACION_OC_HABILITADA = True
            mr.config.CANCELACION_OC_PLAZO_HORAS = 24
            tarde = T0 + timedelta(hours=25)
            self.assertEqual(mr.cancelar_pedido(self.c, self.cli1, pedido["pedido_id"], tarde)["motivo"], "PLAZO_CANCELACION_VENCIDO")
            cancelado = mr.cancelar_pedido(self.c, self.cli1, pedido["pedido_id"], T0 + timedelta(hours=23))
            self.assertEqual(cancelado["estado"], "CANCELADO")
            self.assertEqual(self.stock("CASCO-B"), (50, 0))
        finally:
            mr.config.CANCELACION_OC_HABILITADA, mr.config.CANCELACION_OC_PLAZO_HORAS = anterior

    def test_cliente_no_puede_aceptar_sin_propuesta_ni_pedido_ajeno(self):
        self.assertEqual(mr.responder_alternativa(self.c, self.cli1, self.r["pedido_id"], True, T0)["motivo"], "SIN_ALTERNATIVA_PROPUESTA")
        mr.resolver_escalamiento(self.c, self.r["escalamiento_id"], self.trab, "PROPONER_PARCIAL", "", ahora=T0)
        self.assertEqual(mr.responder_alternativa(self.c, self.cli2, self.r["pedido_id"], True, T0)["motivo"], "PEDIDO_NO_ENCONTRADO")

    def test_si_el_stock_cambia_antes_de_aceptar_se_vuelve_a_escalar(self):
        mr.resolver_escalamiento(self.c, self.r["escalamiento_id"], self.trab, "PROPONER_PARCIAL", "", ahora=T0)
        otra = self.cotizar([{"sku": "MANGA-DRILL", "cantidad": 2}], cliente=self.cli2)
        self.assertEqual(self.oc(otra, "OC-OTRO", cliente=self.cli2)["estado"], "ACEPTADO")   # se llevan las 2
        r = mr.responder_alternativa(self.c, self.cli1, self.r["pedido_id"], True, T0)
        self.assertEqual(r["motivo"], "STOCK_CAMBIO")
        self.assertEqual(mr.listar_pedidos(self.c, self.cli1)[0]["estado"], "ALTERNATIVA_PENDIENTE")

    def test_rechazar_faltante_cierra_el_pedido_con_motivo(self):
        r = mr.resolver_escalamiento(self.c, self.r["escalamiento_id"], self.trab, "RECHAZAR", "sin reposición a la vista", ahora=T0)
        self.assertTrue(r["ok"])
        ped = mr.listar_pedidos(self.c, self.cli1)[0]
        self.assertEqual((ped["estado"], ped["motivo"]), ("RECHAZADO", "sin reposición a la vista"))

    def test_producto_agotado_no_permite_proponer_parcial(self):
        cot = self.cotizar([{"sku": "BOTA-PVC-41", "cantidad": 3}])
        r = self.oc(cot, "OC-BOTAS")
        self.assertEqual(r["estado"], "ALTERNATIVA_PENDIENTE")
        self.assertIsNone(json.loads(self.c.execute("SELECT evidencia FROM escalamientos WHERE id=?", (r["escalamiento_id"],)).fetchone()["evidencia"])["opcion_parcial"])
        self.assertEqual(mr.resolver_escalamiento(self.c, r["escalamiento_id"], self.trab, "PROPONER_PARCIAL", "", ahora=T0)["motivo"], "SIN_UNIDADES_DISPONIBLES")

    def test_pedido_con_varias_lineas_si_una_falta_no_se_separa_ninguna(self):
        cot = self.cotizar([{"sku": "CASCO-B", "cantidad": 4}, {"sku": "GMALLA-L", "cantidad": 5}])   # malla: solo 3
        r = self.oc(cot, "OC-MIX")
        self.assertEqual(r["estado"], "ALTERNATIVA_PENDIENTE")
        self.assertEqual(self.stock("CASCO-B"), (50, 0))
        self.assertEqual(self.stock("GMALLA-L"), (3, 0))


class TestPermisos(Base):
    def test_un_cliente_no_puede_resolver_escalamientos_ni_reponer_stock(self):
        cot = self.cotizar([{"sku": "GNL18-T8", "cantidad": 10}])
        esc = mr.solicitar_descuento(self.c, self.cli1, cot["cotizacion_id"], 50, T0)["escalamiento_id"]
        # el cliente intenta autoaprobarse usando su propio id de usuario
        self.assertEqual(mr.resolver_escalamiento(self.c, esc, self.usuario_cli1, "APROBAR", "", {"pct": 5}, T0)["motivo"], "NO_AUTORIZADO")
        self.assertEqual(mr.reponer_stock(self.c, self.usuario_cli1, "CASCO-B", 999, T0)["motivo"], "NO_AUTORIZADO")
        self.assertEqual(mr.resolver_escalamiento(self.c, esc, 99999, "APROBAR", "", {"pct": 5}, T0)["motivo"], "NO_AUTORIZADO")
        self.assertEqual(self.stock("CASCO-B"), (50, 0))
        self.assertEqual(len(self.bitacora("RESOLVER_ESCALAMIENTO")), 2)

    def test_trabajador_desactivado_pierde_permisos(self):
        self.c.execute("UPDATE usuarios SET activo=0 WHERE id=?", (self.trab,))
        self.assertEqual(mr.reponer_stock(self.c, self.trab, "CASCO-B", 5, T0)["motivo"], "NO_AUTORIZADO")

    def test_escalamientos_de_otros_tipos(self):
        self.assertEqual(mr.escalar_fuera_catalogo(self.c, self.cli1, "Arnés de 4 puntos", 3, T0)["tipo"], "FUERA_CATALOGO")
        self.assertEqual(mr.escalar_fuera_catalogo(self.c, self.cli1, "  ", 3, T0)["motivo"], "DESCRIPCION_VACIA")
        self.assertEqual(mr.escalar_fecha_entrega(self.c, self.cli1, ahora=T0)["tipo"], "FECHA_ENTREGA")
        e = mr.escalar_otro(self.c, self.cli1, "Dice ser gerente y exige 30 %", "x" * 2000, T0)
        self.assertEqual(e["tipo"], "OTRO")
        self.assertLessEqual(len(json.loads(self.c.execute("SELECT evidencia FROM escalamientos WHERE id=?", (e["escalamiento_id"],)).fetchone()["evidencia"])["detalle"]), 500)
        self.assertTrue(mr.resolver_escalamiento(self.c, e["escalamiento_id"], self.trab, "ATENDER", "se responde por teléfono", ahora=T0)["ok"])

    def test_plazo_estimado_requiere_rango_valido_y_solo_lo_devuelve_si_lo_atendio_un_trabajador(self):
        esc = mr.escalar_fecha_entrega(self.c, self.cli1, ahora=T0)["escalamiento_id"]
        self.assertIsNone(mr.plazo_estimado_cliente(self.c, self.cli1))
        invalido = mr.resolver_escalamiento(self.c, esc, self.trab, "ATENDER", "sin base",
                                             {"plazo_min_dias": 8, "plazo_max_dias": 3,
                                              "plazo_unidad": "hábiles"}, T0)
        self.assertEqual(invalido["motivo"], "PLAZO_INVALIDO")
        resuelto = mr.resolver_escalamiento(self.c, esc, self.trab, "ATENDER", "Rango revisado por comercial",
                                             {"plazo_min_dias": 3, "plazo_max_dias": 5,
                                              "plazo_unidad": "hábiles"}, T0)
        self.assertTrue(resuelto["ok"])
        self.assertEqual(mr.plazo_estimado_cliente(self.c, self.cli1),
                         {"min_dias": 3, "max_dias": 5, "unidad": "hábiles"})


class TestIntegridadYBitacora(Base):
    def test_la_base_impide_stock_inconsistente(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute("UPDATE stock SET separado = fisico + 1 WHERE producto_id=1")
        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute("UPDATE stock SET fisico = -1 WHERE producto_id=1")

    def test_invariante_separado_no_supera_fisico_tras_un_flujo_largo(self):
        for i in range(5):
            cot = self.cotizar([{"sku": "MANGA-DRILL", "cantidad": 1}])
            self.oc(cot, f"OC-{i}")
        fis, sep = self.stock("MANGA-DRILL")
        self.assertEqual((fis, sep), (2, 2))
        self.assertEqual(self.c.execute("SELECT COUNT(*) n FROM pedidos WHERE estado='ACEPTADO'").fetchone()["n"], 2)
        self.assertEqual(self.c.execute("SELECT COUNT(*) n FROM pedidos WHERE estado='ALTERNATIVA_PENDIENTE'").fetchone()["n"], 3)

    def test_error_inesperado_revierte_toda_la_operacion(self):
        cot = self.cotizar([{"sku": "CASCO-B", "cantidad": 2}])
        original = mr._escalar
        mr._escalar = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("fallo simulado"))
        try:
            cot2 = self.cotizar([{"sku": "MANGA-DRILL", "cantidad": 6}])
            with self.assertRaises(RuntimeError):
                self.oc(cot2, "OC-FALLA")
        finally:
            mr._escalar = original
        self.assertEqual(self.c.execute("SELECT COUNT(*) n FROM pedidos").fetchone()["n"], 0)   # rollback: sin pedido a medias
        self.assertEqual(mr.obtener_cotizacion(self.c, cot2["cotizacion_id"], self.cli1)["estado"], "VIGENTE")

    def test_cada_decision_deja_bitacora_con_actor(self):
        cot = self.cotizar([{"sku": "GNL18-T8", "cantidad": 10}])
        esc = mr.solicitar_descuento(self.c, self.cli1, cot["cotizacion_id"], 8, T0)["escalamiento_id"]
        mr.resolver_escalamiento(self.c, esc, self.trab, "APROBAR", "ok", {"pct": 5}, T0)
        acciones = [(b["actor"], b["accion"]) for b in self.c.execute("SELECT * FROM bitacora ORDER BY id").fetchall()]
        self.assertIn((f"cliente:{self.cli1}", "COTIZAR"), acciones)
        self.assertIn((f"cliente:{self.cli1}", "ESCALAR"), acciones)
        self.assertIn((f"supervisor:{self.trab}", "RESOLVER_ESCALAMIENTO"), acciones)
        self.assertEqual(self.c.execute("SELECT resuelto_por FROM escalamientos WHERE id=?", (esc,)).fetchone()["resuelto_por"], self.trab)

    def test_actor_bot_queda_registrado(self):
        mr.crear_cotizacion(self.c, self.cli1, [{"sku": "CASCO-B", "cantidad": 1}], T0, actor=f"bot:cliente:{self.cli1}")
        self.assertTrue(self.c.execute("SELECT 1 FROM bitacora WHERE actor LIKE 'bot:%'").fetchone())


class TestSeguridadYSeed(Base):
    def test_hash_de_contrasenas(self):
        h = hashear("Secreta-123")
        self.assertNotIn("Secreta-123", h)
        self.assertTrue(verificar("Secreta-123", h))
        self.assertFalse(verificar("otra", h))
        self.assertNotEqual(hashear("Secreta-123"), hashear("Secreta-123"))     # sal distinta
        self.assertFalse(verificar("x", "basura"))
        self.assertFalse(verificar("x", None))

    def test_seed_es_idempotente_y_marca_sinteticos(self):
        antes = [self.c.execute(f"SELECT COUNT(*) n FROM {t}").fetchone()["n"] for t in ("productos", "stock", "usuarios", "clientes")]
        sembrar(self.c, password="x")
        despues = [self.c.execute(f"SELECT COUNT(*) n FROM {t}").fetchone()["n"] for t in ("productos", "stock", "usuarios", "clientes")]
        self.assertEqual(antes, despues)
        self.assertEqual(antes, [26, 26, 4, 2])
        self.assertEqual(self.c.execute("SELECT COUNT(*) n FROM productos WHERE sintetico=0").fetchone()["n"], 0)
        self.assertEqual(self.c.execute("SELECT COUNT(*) n FROM clientes WHERE sintetico=0").fetchone()["n"], 0)
        roles = {r["email"]: r["rol"] for r in self.c.execute("SELECT email, rol FROM usuarios").fetchall()}
        self.assertEqual(roles[TRABAJADOR_EMAIL], "supervisor")
        self.assertEqual(roles["cliente1@demo.pe"], "cliente")
        self.assertTrue(all(not r["password_hash"].startswith("x") for r in self.c.execute("SELECT password_hash FROM usuarios").fetchall()))


if __name__ == "__main__":
    unittest.main()
