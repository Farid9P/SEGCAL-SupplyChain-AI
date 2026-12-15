"""Pruebas del paso 4 (panel del trabajador). Ejecutar:  python -m unittest pruebas.test_trabajador -v
Base temporal con datos SINTÉTICOS; sin internet."""
import re

from app import motor_reglas as mr
from app.db import conectar
from app.seed import TRABAJADOR_EMAIL
from pruebas.test_cliente import Cliente
from pruebas.test_web import PW, REGISTRO_OK

RUTAS_GET = ("/trabajador", "/trabajador/escalamientos", "/trabajador/cotizaciones", "/trabajador/pedidos",
             "/trabajador/contactos", "/trabajador/stock", "/trabajador/bitacora")


class Trabajador(Cliente):
    def setUp(self):
        super().setUp()
        self.t = self.app.test_client()
        self.login(TRABAJADOR_EMAIL, c=self.t)
        self.login("cliente1@demo.pe")                    # self.c = cliente 1

    # ---- generadores de escalamientos (los crea el motor, como lo haría el asistente)
    def esc_descuento(self, pct=30):
        cot = self.cotizar([{"sku": "GNL18-T8", "cantidad": 10}])
        return cot, self.motor(mr.solicitar_descuento, self.cli1, cot["cotizacion_id"], pct)["escalamiento_id"]

    def esc_credito(self, dias=30):
        cot = self.cotizar([{"sku": "GNL18-T8", "cantidad": 10}])
        return cot, self.motor(mr.solicitar_credito, self.cli1, cot["cotizacion_id"], dias)["escalamiento_id"]

    def esc_faltante(self, sku="MANGA-DRILL", cant=6, ref="OC-F"):
        ped = self.oc(self.cotizar([{"sku": sku, "cantidad": cant}]), ref)
        return ped, ped["escalamiento_id"]

    # ---- acciones del trabajador por HTTP
    def get(self, ruta, c=None):
        return (c or self.t).get(ruta)

    def html_t(self, ruta):
        return self.get(ruta).get_data(as_text=True)

    def resolver(self, esc_id, decision, nota="", c=None, **extra):
        c = c or self.t
        datos = {"decision": decision, "nota": nota, "csrf_token": self.token(c, "/trabajador"), **extra}
        return c.post(f"/trabajador/escalamientos/{esc_id}/resolver", data=datos, follow_redirects=True).get_data(as_text=True)

    def estado_esc(self, esc_id):
        return self.sql("SELECT estado, decision, nota, resuelto_por FROM escalamientos WHERE id=?", esc_id)[0]

    def post_t(self, ruta, **datos):
        datos["csrf_token"] = self.token(self.t, "/trabajador")
        return self.t.post(ruta, data=datos, follow_redirects=True).get_data(as_text=True)


class TestAccesoTrabajador(Trabajador):
    def test_anonimo_redirigido_y_cliente_con_403(self):
        _, esc = self.esc_descuento()
        rutas = RUTAS_GET + (f"/trabajador/escalamientos/{esc}", "/trabajador/cotizaciones/1", "/trabajador/pedidos/1", "/trabajador/contactos/1")
        anon = self.app.test_client()
        for r in rutas:
            self.assertEqual(anon.get(r).status_code, 302, r)
            self.assertEqual(self.c.get(r).status_code, 403, r)          # self.c es un cliente
            self.assertEqual(self.t.get(r).status_code in (200, 404), True, r)

    def test_el_cliente_no_puede_ejecutar_ninguna_accion_del_panel(self):
        _, esc = self.esc_descuento()
        ped, esc_f = self.esc_faltante()
        tok = self.token(self.c, "/cliente")
        acciones = [(f"/trabajador/escalamientos/{esc}/resolver", {"decision": "APROBAR", "pct": "5"}),
                    (f"/trabajador/escalamientos/{esc_f}/resolver", {"decision": "PROPONER_PARCIAL"}),
                    ("/trabajador/stock/reponer", {"sku": "CASCO-B", "cantidad": "999"}),
                    (f"/trabajador/pedidos/{ped['pedido_id']}/completar-saldo", {})]
        for ruta, datos in acciones:
            self.assertEqual(self.c.post(ruta, data={**datos, "csrf_token": tok}).status_code, 403, ruta)
        self.assertEqual(self.estado_esc(esc)["estado"], "ABIERTO")
        self.assertEqual(self.estado_esc(esc_f)["estado"], "ABIERTO")
        self.assertEqual(self.stock("CASCO-B"), (50, 0))

    def test_post_sin_csrf_se_rechaza(self):
        _, esc = self.esc_descuento()
        self.assertEqual(self.t.post(f"/trabajador/escalamientos/{esc}/resolver", data={"decision": "RECHAZAR", "nota": "x"}).status_code, 400)
        self.assertEqual(self.t.post("/trabajador/stock/reponer", data={"sku": "CASCO-B", "cantidad": "5"}).status_code, 400)
        self.assertEqual(self.estado_esc(esc)["estado"], "ABIERTO")
        self.assertEqual(self.stock("CASCO-B"), (50, 0))

    def test_contador_de_abiertos_en_el_menu(self):
        self.assertNotIn('class="contador"', self.html_t("/trabajador"))
        self.esc_descuento()
        self.esc_faltante()
        self.assertIn('<span class="contador" title="Escalamientos abiertos">2</span>', self.html_t("/trabajador"))
        self.assertNotIn("Escalamientos abiertos", self.html("/cliente"))          # el cliente no ve el contador

    def test_menu_del_trabajador_y_no_del_cliente(self):
        h = self.html_t("/trabajador")
        for t in ("Escalamientos", "Cotizaciones", "Pedidos", "Contactos", "Stock", "Bitácora"):
            self.assertIn(t, h)
        self.assertNotIn('aria-label="Menú del cliente"', h)
        self.assertNotIn('aria-label="Menú del trabajador"', self.html("/cliente"))


class TestBandeja(Trabajador):
    def test_vacia(self):
        self.assertIn("No hay escalamientos con ese filtro", self.html_t("/trabajador/escalamientos"))
        self.assertIn("No hay escalamientos abiertos", self.html_t("/trabajador"))

    def test_lista_con_cliente_tipo_y_orden_de_antiguedad(self):
        _, e1 = self.esc_descuento()
        _, e2 = self.esc_faltante()
        h = self.html_t("/trabajador/escalamientos")
        self.assertIn("Alimentos Andinos Demo", h)
        self.assertIn("Descuento", h)
        self.assertIn("Faltante de stock", h)
        self.assertLess(h.index(f"ESC-{e1:04d}"), h.index(f"ESC-{e2:04d}"))          # el más antiguo primero
        self.assertIn(f"ESC-{e1:04d}", self.html_t("/trabajador"))

    def test_filtros_estado_y_tipo(self):
        _, e1 = self.esc_descuento()
        _, e2 = self.esc_faltante()
        self.resolver(e1, "RECHAZAR", "fuera de política")
        abiertos = self.html_t("/trabajador/escalamientos")
        self.assertNotIn(f"ESC-{e1:04d}", abiertos)
        self.assertIn(f"ESC-{e2:04d}", abiertos)
        res = self.html_t("/trabajador/escalamientos?estado=RESUELTO")
        self.assertIn(f"ESC-{e1:04d}", res)
        self.assertNotIn(f"ESC-{e2:04d}", res)
        todos = self.html_t("/trabajador/escalamientos?estado=TODOS")
        self.assertTrue(f"ESC-{e1:04d}" in todos and f"ESC-{e2:04d}" in todos)
        solo_f = self.html_t("/trabajador/escalamientos?estado=TODOS&tipo=FALTANTE")
        self.assertNotIn(f"ESC-{e1:04d}", solo_f)
        self.assertEqual(self.t.get("/trabajador/escalamientos?estado=HACK&tipo=x'--").status_code, 200)

    def test_detalle_inexistente_o_con_id_raro(self):
        self.assertEqual(self.t.get("/trabajador/escalamientos/99999").status_code, 404)
        self.assertEqual(self.t.get("/trabajador/escalamientos/abc").status_code, 404)
        self.assertEqual(self.t.post("/trabajador/escalamientos/99999/resolver",
                                     data={"decision": "APROBAR", "csrf_token": self.token(self.t, "/trabajador")}).status_code, 404)


class TestEvidenciaPorTipo(Trabajador):
    def test_descuento(self):
        _, esc = self.esc_descuento(30)
        h = self.html_t(f"/trabajador/escalamientos/{esc}")
        self.assertIn("30 %", h)
        self.assertIn("S/ 195.50", h)
        self.assertIn("10 %", h)                                # tope visible
        self.assertIn("Tu decisión", h)
        self.assertIn('name="pct"', h)

    def test_credito(self):
        _, esc = self.esc_credito(45)
        h = self.html_t(f"/trabajador/escalamientos/{esc}")
        self.assertIn("45 días", h)
        self.assertIn('name="dias"', h)

    def test_faltante_con_opcion_parcial(self):
        _, esc = self.esc_faltante()
        h = self.html_t(f"/trabajador/escalamientos/{esc}")
        self.assertRegex(h, r"<td class=\"der\">6</td><td class=\"der\">2</td><td class=\"der\">4</td>")
        self.assertIn("primero 2 × MANGA-DRILL", h)
        self.assertIn("saldo de 4 × MANGA-DRILL", h)
        self.assertIn("sin fecha confirmada", h)
        self.assertIn("Proponer entrega parcial al cliente", h)
        self.assertIn("OC-F", h)

    def test_faltante_sin_unidades_no_ofrece_parcial(self):
        _, esc = self.esc_faltante("BOTA-PVC-41", 3, "OC-B")
        h = self.html_t(f"/trabajador/escalamientos/{esc}")
        self.assertIn("no se puede ofrecer entrega parcial", h)
        self.assertNotIn("Proponer entrega parcial al cliente", h)
        self.assertIn("Rechazar", h)

    def test_cantidad_inusual_fuera_catalogo_fecha_y_oc(self):
        e1 = self.motor(mr.crear_cotizacion, self.cli1, [{"sku": "TAPON-NYL", "cantidad": 900}])["escalamiento_id"]
        self.assertIn("900 × TAPON-NYL", self.html_t(f"/trabajador/escalamientos/{e1}"))
        e2 = self.motor(mr.escalar_fuera_catalogo, self.cli1, "Arnés de 4 puntos", 3)["escalamiento_id"]
        h2 = self.html_t(f"/trabajador/escalamientos/{e2}")
        self.assertIn("Arnés de 4 puntos", h2)
        self.assertIn("cantidad: 3", h2)
        e3 = self.motor(mr.escalar_fecha_entrega, self.cli1)["escalamiento_id"]
        self.assertIn("plazo de entrega", self.html_t(f"/trabajador/escalamientos/{e3}"))
        cot = self.cotizar([{"sku": "CASCO-B", "cantidad": 2}])
        r = self.motor(mr.registrar_oc, self.cli1, cot["cotizacion_id"], "OC-MAL",
                       [{"sku": "CASCO-B", "cantidad": 3, "precio_unitario": 28.52}],
                       medio_pago="EFECTIVO")
        h4 = self.html_t(f"/trabajador/escalamientos/{r['escalamiento_id']}")
        self.assertIn("OC-MAL", h4)
        self.assertIn("cantidad distinta (cotizado 2, en la OC 3)", h4)
        self.assertIn("No se creó ningún pedido", h4)


class TestResolverDescuentoYCredito(Trabajador):
    def test_aprobar_descuento_crea_version_y_el_cliente_la_ve(self):
        cot, esc = self.esc_descuento()
        h = self.resolver(esc, "APROBAR", "cliente frecuente", pct="5")
        self.assertIn("Decisión registrada: aprobar.", h)
        self.assertIn("Resolución", h)
        self.assertIn("supervisor@segcal-demo.pe", h)                 # quién decidió
        est = self.estado_esc(esc)
        self.assertEqual((est["estado"], est["decision"], est["nota"], est["resuelto_por"]), ("RESUELTO", "APROBAR", "cliente frecuente", self.trab))
        lista = self.html("/cliente/cotizaciones")
        self.assertIn(f"{cot['numero']}-v2", lista)
        v2 = self.sql("SELECT id FROM cotizaciones WHERE numero=? AND version=2", cot["numero"])[0]["id"]
        det = self.html(f"/cliente/cotizaciones/{v2}")
        self.assertIn("5.0 %", det)
        self.assertIn("S/ 185.73", det)

    def test_porcentajes_invalidos_no_se_aprueban(self):
        _, esc = self.esc_descuento()
        for pct in ("15", "10.5", "0", "-3", "abc", "", "nan", "inf", "5; DROP"):
            h = self.resolver(esc, "APROBAR", "x", pct=pct)
            self.assertIn("no superar 10 %", h, pct)
        self.assertEqual(self.estado_esc(esc)["estado"], "ABIERTO")
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM cotizaciones")[0]["n"], 1)

    def test_coma_decimal_y_tope_exacto(self):
        _, esc = self.esc_descuento()
        self.assertIn("Decisión registrada", self.resolver(esc, "APROBAR", "", pct="7,5"))
        _, esc2 = self.esc_descuento()
        self.assertIn("Decisión registrada", self.resolver(esc2, "APROBAR", "", pct="10"))

    def test_rechazar_exige_nota_y_deja_la_cotizacion_igual(self):
        cot, esc = self.esc_descuento()
        self.assertIn("debes escribir una nota", self.resolver(esc, "RECHAZAR", "   "))
        self.assertEqual(self.estado_esc(esc)["estado"], "ABIERTO")
        self.assertIn("Decisión registrada: rechazar.", self.resolver(esc, "RECHAZAR", "fuera de política"))
        c = mr.obtener_cotizacion(conectar(self.db), cot["cotizacion_id"], self.cli1)
        self.assertEqual((c["estado"], c["descuento_pct"], c["total"]), ("VIGENTE", 0, 195.5))

    def test_resolver_dos_veces_o_decision_ajena_al_tipo(self):
        _, esc = self.esc_descuento()
        self.assertIn("no es válida", self.resolver(esc, "PROPONER_PARCIAL"))
        self.assertIn("no es válida", self.resolver(esc, "BORRAR_TODO"))
        self.resolver(esc, "RECHAZAR", "no")
        self.assertIn("ya fue resuelto", self.resolver(esc, "APROBAR", "", pct="5"))
        self.assertEqual(self.estado_esc(esc)["decision"], "RECHAZAR")

    def test_el_trabajador_siempre_sale_de_la_sesion(self):
        _, esc = self.esc_descuento()
        self.resolver(esc, "RECHAZAR", "no", trabajador_id="999", resuelto_por="1", usuario_id="1")
        self.assertEqual(self.estado_esc(esc)["resuelto_por"], self.trab)

    def test_aprobar_credito_y_dias_no_permitidos(self):
        cot, esc = self.esc_credito(45)
        self.assertIn("deben ser 15 o 30", self.resolver(esc, "APROBAR", "", dias="45"))
        self.assertIn("deben ser 15 o 30", self.resolver(esc, "APROBAR", "", dias="abc"))
        self.assertEqual(self.estado_esc(esc)["estado"], "ABIERTO")
        self.assertIn("Decisión registrada", self.resolver(esc, "APROBAR", "ok", dias="15"))
        v2 = self.sql("SELECT id FROM cotizaciones WHERE numero=? AND version=2", cot["numero"])[0]["id"]
        self.assertIn("Crédito a 15 días", self.html(f"/cliente/cotizaciones/{v2}"))

    def test_no_se_aprueba_sobre_una_cotizacion_ya_vencida(self):
        cot, esc = self.esc_descuento()
        con = conectar(self.db)
        con.execute("UPDATE cotizaciones SET vigente_hasta='2020-01-01T00:00:00' WHERE id=?", (cot["cotizacion_id"],))
        con.close()
        self.assertIn("ya no está vigente", self.resolver(esc, "APROBAR", "", pct="5"))
        self.assertEqual(self.estado_esc(esc)["estado"], "ABIERTO")


class TestResolverFaltante(Trabajador):
    def test_supervisor_ofrece_espera_y_cliente_la_acepta_sin_fecha(self):
        ped, esc = self.esc_faltante()
        pantalla = self.html_t(f"/trabajador/escalamientos/{esc}")
        self.assertIn("Proponer esperar la reposición", pantalla)
        self.assertIn("Decisión registrada", self.resolver(esc, "PROPONER_ESPERA", "esperar reposición"))
        cliente = self.html(f"/cliente/pedidos/{ped['pedido_id']}")
        self.assertIn("esperar la reposición", cliente)
        self.post_alt(ped["pedido_id"], "aceptar")
        cliente = self.html(f"/cliente/pedidos/{ped['pedido_id']}")
        self.assertIn("está en espera de reposición", cliente)
        self.assertNotIn("fecha confirmada", cliente.lower())
        self.assertEqual(self.stock("MANGA-DRILL"), (2, 0))
        self.assertEqual(self.motor(mr.completar_saldo, self.trab, ped["pedido_id"])["motivo"], "SALDO_NO_DISPONIBLE")
        self.assertIn("Confirmar pedido tras reposición", self.html_t(f"/trabajador/pedidos/{ped['pedido_id']}"))
        self.motor(mr.reponer_stock, self.trab, "MANGA-DRILL", 5)  # simula la señal de recepción de Logística
        self.assertIn("Saldo completado", self.post_t(f"/trabajador/pedidos/{ped['pedido_id']}/completar-saldo"))
        self.assertEqual(self.stock("MANGA-DRILL"), (7, 6))
        self.assertIn("Pedido aceptado", self.html(f"/cliente/pedidos/{ped['pedido_id']}"))

    def test_flujo_completo_parcial_saldo_y_reposicion(self):
        ped, esc = self.esc_faltante()
        pid = ped["pedido_id"]
        self.assertIn("Decisión registrada", self.resolver(esc, "PROPONER_PARCIAL", "ofrecer las 2 disponibles"))
        self.assertEqual(self.stock("MANGA-DRILL"), (2, 0))                      # aún sin separar
        self.assertIn("Sí, acepto entregas parciales", self.html(f"/cliente/pedidos/{pid}"))
        self.post_alt(pid, "aceptar")                                            # el cliente acepta
        self.assertEqual(self.stock("MANGA-DRILL"), (2, 2))
        det = self.html_t(f"/trabajador/pedidos/{pid}")
        self.assertIn("Completar saldo", det)
        self.assertIn("aún no hay stock suficiente", self.post_t(f"/trabajador/pedidos/{pid}/completar-saldo").lower().replace("aún", "aún"))
        self.motor(mr.reponer_stock, self.trab, "MANGA-DRILL", 10)  # simula la señal de recepción de Logística
        self.assertIn("Saldo completado", self.post_t(f"/trabajador/pedidos/{pid}/completar-saldo"))
        self.assertEqual(self.stock("MANGA-DRILL"), (12, 6))
        self.assertIn("Aceptado", self.html(f"/cliente/pedidos/{pid}"))
        self.assertNotIn("Completar saldo", self.html_t(f"/trabajador/pedidos/{pid}"))

    def test_rechazar_faltante_el_cliente_ve_el_motivo(self):
        ped, esc = self.esc_faltante()
        self.assertIn("debes escribir una nota", self.resolver(esc, "RECHAZAR", ""))
        self.resolver(esc, "RECHAZAR", "sin reposición a la vista")
        self.assertIn("sin reposición a la vista", self.html(f"/cliente/pedidos/{ped['pedido_id']}"))
        self.assertEqual(self.stock("MANGA-DRILL"), (2, 0))

    def test_no_se_puede_proponer_parcial_si_no_hay_unidades(self):
        ped, esc = self.esc_faltante("BOTA-PVC-41", 3, "OC-B")
        self.assertIn("No hay unidades disponibles", self.resolver(esc, "PROPONER_PARCIAL", "forzado"))   # POST armado a mano
        self.assertEqual(self.estado_esc(esc)["estado"], "ABIERTO")

    def test_completar_saldo_en_pedido_que_no_corresponde(self):
        ped = self.oc(self.cotizar([{"sku": "CASCO-B", "cantidad": 2}]), "OC-OK")
        self.assertIn("no admite completar saldo", self.post_t(f"/trabajador/pedidos/{ped['pedido_id']}/completar-saldo"))
        self.assertEqual(self.t.post("/trabajador/pedidos/99999/completar-saldo",
                                     data={"csrf_token": self.token(self.t, "/trabajador")}).status_code, 404)


class TestResolverOtros(Trabajador):
    def test_cantidad_inusual_aprobada_crea_cotizacion_para_el_cliente(self):
        esc = self.motor(mr.crear_cotizacion, self.cli1, [{"sku": "TAPON-NYL", "cantidad": 900}])["escalamiento_id"]
        self.assertIn("Decisión registrada", self.resolver(esc, "APROBAR", "pedido grande autorizado"))
        self.assertIn("TAPON-NYL", self.html("/cliente/cotizaciones/1"))
        self.assertIn("900", self.html("/cliente/cotizaciones/1"))

    def test_atender_fuera_de_catalogo_fecha_y_oc(self):
        e1 = self.motor(mr.escalar_fuera_catalogo, self.cli1, "Arnés", 2)["escalamiento_id"]
        e2 = self.motor(mr.escalar_fecha_entrega, self.cli1)["escalamiento_id"]
        e3 = self.motor(mr.escalar_otro, self.cli1, "Dice ser gerente", "exige 30 %")["escalamiento_id"]
        for e in (e1, e3):
            self.assertIn("marcar como atendido", self.resolver(e, "ATENDER", "se respondió por teléfono").lower())
            self.assertEqual(self.estado_esc(e)["estado"], "RESUELTO")
        self.assertIn("rango validado", self.resolver(e2, "ATENDER", "Validado por logística",
                                                     plazo_min_dias="3", plazo_max_dias="5",
                                                     plazo_unidad="hábiles").lower())
        self.assertEqual(self.estado_esc(e2)["estado"], "RESUELTO")
        self.assertEqual(self.resolver(e1, "APROBAR", ""), self.resolver(e1, "APROBAR", ""))      # estable al repetir

    def test_textos_hostiles_se_escapan_en_todo_el_panel(self):
        mal = "<script>alert(1)</script>"
        e = self.motor(mr.escalar_fuera_catalogo, self.cli1, mal, 1)["escalamiento_id"]
        self.assertNotIn("<script>alert(1)", self.html_t(f"/trabajador/escalamientos/{e}"))
        self.resolver(e, "ATENDER", mal)
        h = self.html_t(f"/trabajador/escalamientos/{e}")
        self.assertNotIn("<script>alert(1)", h)
        self.assertIn("&lt;script&gt;", h)
        self.registrar(c=self.app.test_client(), empresa=mal + " S.A.C.")
        for r in ("/trabajador/contactos", "/trabajador/escalamientos?estado=TODOS", "/trabajador/bitacora"):
            self.assertNotIn("<script>alert(1)", self.html_t(r), r)


class TestDocumentos(Trabajador):
    def test_cotizaciones_de_todos_los_clientes_y_filtro(self):
        a = self.cotizar([{"sku": "CASCO-B", "cantidad": 2}])
        b = self.cotizar([{"sku": "CASCO-A", "cantidad": 1}], cliente=self.cli2)
        self.oc(a, "OC-1")
        h = self.html_t("/trabajador/cotizaciones")
        self.assertIn("Alimentos Andinos Demo", h)
        self.assertIn("Planta Norte Demo", h)
        solo = self.html_t("/trabajador/cotizaciones?estado=VIGENTE")
        self.assertIn(b["codigo"], solo)
        self.assertNotIn(a["codigo"], solo)
        self.assertEqual(self.t.get("/trabajador/cotizaciones?estado=zzz").status_code, 200)

    def test_cotizaciones_permiten_buscar_y_mostrar_solo_la_ultima_version(self):
        original = self.cotizar([{"sku": "CASCO-B", "cantidad": 2}])
        nueva = self.motor(mr.editar_cotizacion, self.cli1, original["cotizacion_id"],
                           [{"sku": "CASCO-B", "cantidad": 4}])
        self.cotizar([{"sku": "CASCO-A", "cantidad": 1}], cliente=self.cli2)
        ultimas = self.html_t("/trabajador/cotizaciones?versiones=ultima")
        self.assertIn(nueva["codigo"], ultimas)
        filas_ultimas = re.search(r"<tbody>(.*?)</tbody>", ultimas, re.S).group(1)
        self.assertNotIn(original["codigo"], filas_ultimas)
        buscada = self.html_t("/trabajador/cotizaciones?q=" + nueva["codigo"])
        self.assertIn(nueva["codigo"], buscada)
        filas_busqueda = re.search(r"<tbody>(.*?)</tbody>", buscada, re.S).group(1)
        self.assertNotIn("COT-0002-v1", filas_busqueda)

    def test_detalle_de_cualquier_cliente(self):
        b = self.cotizar([{"sku": "CASCO-A", "cantidad": 1}], cliente=self.cli2)
        h = self.html_t(f"/trabajador/cotizaciones/{b['cotizacion_id']}")
        self.assertIn("Planta Norte Demo", h)
        self.assertIn("CASCO-A", h)
        self.assertIn("sin IGV", h)
        self.assertNotIn("costo", h.lower())
        self.assertEqual(self.t.get("/trabajador/cotizaciones/99999").status_code, 404)

    def test_detalle_de_cotizacion_enlaza_folio_y_oc_del_pedido(self):
        cot = self.cotizar([{"sku": "GNL26-T8", "cantidad": 2}])
        pedido = self.oc(cot, "OC-TRAZA-SUP")
        h = self.html_t(f"/trabajador/cotizaciones/{cot['cotizacion_id']}")
        self.assertIn(pedido["codigo"], h)
        self.assertIn("OC-TRAZA-SUP", h)

    def test_pedidos_lista_y_detalle(self):
        ped, esc = self.esc_faltante()
        self.oc(self.cotizar([{"sku": "CASCO-B", "cantidad": 2}], cliente=self.cli2), "OC-2", cliente=self.cli2)
        h = self.html_t("/trabajador/pedidos")
        self.assertIn("Alimentos Andinos Demo", h)
        self.assertIn("Planta Norte Demo", h)
        self.assertIn("En revisión de SEGCAL", h)
        solo = self.html_t("/trabajador/pedidos?estado=ACEPTADO")
        self.assertIn("OC-2", solo)
        self.assertNotIn("OC-F", solo)
        det = self.html_t(f"/trabajador/pedidos/{ped['pedido_id']}")
        self.assertIn(f"ESC-{esc:04d}", det)
        self.assertIn(ped["codigo"], det)
        self.assertIn(ped["oc_ref"], det)
        self.assertEqual(self.t.get("/trabajador/pedidos/99999").status_code, 404)

    def test_buscar_pedidos_por_folio_y_referencia_de_oc(self):
        pedido = self.oc(self.cotizar([{"sku": "GNL26-T8", "cantidad": 2}]), "OC-BUSCAR-SUP")
        por_pedido = self.html_t(f"/trabajador/pedidos?q={pedido['codigo']}")
        self.assertIn("OC-BUSCAR-SUP", por_pedido)
        por_oc = self.html_t("/trabajador/pedidos?q=OC-BUSCAR-SUP")
        self.assertIn(pedido["codigo"], por_oc)
        self.assertNotIn("OC-2", por_oc)
        por_cotizacion = self.html_t(f"/trabajador/pedidos?q={pedido['cotizacion_codigo']}")
        self.assertIn("OC-BUSCAR-SUP", por_cotizacion)


class TestContactos(Trabajador):
    def test_lista_con_datos_simples(self):
        h = self.html_t("/trabajador/contactos")
        for dato in ("Alimentos Andinos Demo S.A.C.", "20000000011", "Av. Ficticia 123 - Lima", "900000001", "Ana Demo",
                     "Planta Norte Demo S.A.C.", "20000000022", "Beto Demo"):
            self.assertIn(dato, h)
        self.assertEqual(h.count('class="etiqueta supersedida">demo'), 2)

    def test_cliente_registrado_por_la_web_aparece_sin_etiqueta_demo(self):
        self.registrar(c=self.app.test_client())
        h = self.html_t("/trabajador/contactos")
        self.assertIn("Importadora Demo S.A.C.", h)
        self.assertEqual(h.count('class="etiqueta supersedida">demo'), 2)

    def test_busqueda(self):
        self.assertIn("Beto Demo", self.html_t("/trabajador/contactos?q=beto"))
        self.assertNotIn("Ana Demo", self.html_t("/trabajador/contactos?q=beto"))
        self.assertIn("Ana Demo", self.html_t("/trabajador/contactos?q=20000000011"))
        self.assertIn("Ana Demo", self.html_t("/trabajador/contactos?q=cliente1@"))
        self.assertIn("No se encontraron clientes", self.html_t("/trabajador/contactos?q=zzz"))
        self.assertIn("No se encontraron clientes", self.html_t("/trabajador/contactos?q=%25"))      # '%' literal, no comodín
        for q in ("'; DROP TABLE clientes;--", "_", "a" * 5000):
            self.assertEqual(self.t.get("/trabajador/contactos", query_string={"q": q}).status_code, 200)

    def test_detalle_muestra_solo_lo_de_ese_cliente(self):
        a = self.cotizar([{"sku": "CASCO-B", "cantidad": 2}])
        self.oc(a, "OC-A")
        b = self.cotizar([{"sku": "CASCO-A", "cantidad": 1}], cliente=self.cli2)
        self.esc_descuento()
        h1 = self.html_t(f"/trabajador/contactos/{self.cli1}")
        self.assertIn(a["codigo"], h1)
        self.assertIn("OC OC-A", h1)
        self.assertIn("ESC-", h1)
        self.assertNotIn(b["codigo"], h1)
        h2 = self.html_t(f"/trabajador/contactos/{self.cli2}")
        self.assertIn(b["codigo"], h2)
        self.assertIn("Sin pedidos", h2)
        self.assertEqual(self.t.get("/trabajador/contactos/99999").status_code, 404)

    def test_contadores_de_la_lista(self):
        self.esc_descuento()
        fila = re.search(r"<tr><td><strong>Alimentos Andinos.*?</tr>", self.html_t("/trabajador/contactos"), re.S).group(0)
        self.assertRegex(fila, r'<td class="der">1</td><td class="der">0</td><td class="der">0</td><td class="der">1</td>')


class TestStockPanel(Trabajador):
    def test_muestra_fisico_separado_y_disponible(self):
        self.oc(self.cotizar([{"sku": "GNL26-T8", "cantidad": 5}]), "OC-S")
        fila = re.search(r'<tr data-sku="GNL26-T8">.*?</tr>', self.html_t("/trabajador/stock"), re.S).group(0)
        self.assertRegex(fila, r'<td class="der">20</td>\s*<td class="der">5</td>\s*<td class="der">15</td>')
        self.assertEqual(len(self.filas(self.html_t("/trabajador/stock"))), 26)
        self.assertNotIn("costo", self.html_t("/trabajador/stock").lower())

    def test_filtros(self):
        self.assertEqual(self.filas(self.html_t("/trabajador/stock?filtro=agotado")), ["BOTA-PVC-41"])
        self.assertEqual(sorted(self.filas(self.html_t("/trabajador/stock?filtro=bajo"))), ["GMALLA-L", "MANGA-DRILL"])
        self.assertIn("No hay productos", self.html_t("/trabajador/stock?filtro=separado"))
        self.oc(self.cotizar([{"sku": "CASCO-B", "cantidad": 2}]), "OC-C")
        self.assertEqual(self.filas(self.html_t("/trabajador/stock?filtro=separado")), ["CASCO-B"])
        self.assertEqual(self.filas(self.html_t("/trabajador/stock?q=kevlar")), ["GKEV-L", "GKEV-M"])
        self.assertEqual(self.t.get("/trabajador/stock?filtro=zzz").status_code, 200)

    def test_reponer(self):
        self.app.config["COMERCIAL_REPOSICION_HABILITADA"] = True
        h = self.post_t("/trabajador/stock/reponer", sku="BOTA-PVC-41", cantidad="20")
        self.assertIn("Solicitud REP-0001 registrada como pendiente para Logística", h)
        self.assertIn("El inventario no se modificó", h)
        self.assertEqual(self.stock("BOTA-PVC-41"), (0, 0))
        self.assertIn("BOTA-PVC-41", self.filas(self.html_t("/trabajador/stock?filtro=agotado")))
        req = self.sql("SELECT codigo,estado,cantidad FROM solicitudes_reposicion")[0]
        self.assertEqual((req["codigo"], req["estado"], req["cantidad"]), ("REP-0001", "SOLICITADA", 20))

    def test_reponer_con_datos_invalidos(self):
        self.app.config["COMERCIAL_REPOSICION_HABILITADA"] = True
        for cant in ("0", "-5", "abc", "", "2.5", "1e3"):
            self.assertIn("cantidad entera mayor que cero", self.post_t("/trabajador/stock/reponer", sku="CASCO-B", cantidad=cant), cant)
        self.assertIn("no existe", self.post_t("/trabajador/stock/reponer", sku="NO-EXISTE", cantidad="5"))
        self.assertEqual(self.stock("CASCO-B"), (50, 0))

    def test_la_reposicion_queda_en_bitacora_con_el_trabajador(self):
        self.app.config["COMERCIAL_REPOSICION_HABILITADA"] = True
        self.post_t("/trabajador/stock/reponer", sku="CASCO-B", cantidad="7")
        fila = self.sql("SELECT actor, resultado, detalle FROM bitacora WHERE accion='SOLICITAR_REPOSICION'")[0]
        self.assertEqual((fila["actor"], fila["resultado"]), (f"supervisor:{self.trab}", "SOLICITADA"))
        self.assertIn('"cantidad": 7', fila["detalle"])
        self.assertIn("REP-0001", self.html_t("/trabajador/stock"))
        self.assertEqual(self.sql("SELECT COUNT(*) n FROM notificaciones_internas WHERE tipo='REPOSICION'")[0]["n"], 1)


class TestBitacoraPanel(Trabajador):
    def test_muestra_eventos_de_todos_los_actores(self):
        _, esc = self.esc_descuento()
        self.resolver(esc, "RECHAZAR", "no")
        h = self.html_t("/trabajador/bitacora")
        for t in ("COTIZAR", "ESCALAR", "RESOLVER_ESCALAMIENTO", "LOGIN", f"cliente:{self.cli1}", f"supervisor:{self.trab}"):
            self.assertIn(t, h)

    def test_filtros_y_paginacion_robusta(self):
        self.esc_descuento()
        solo = self.html_t("/trabajador/bitacora?accion=ESCALAR")
        self.assertIn("<code>ESCALAR</code>", solo)
        self.assertNotIn("<code>COTIZAR</code>", solo)
        self.assertIn("ESCALAR", self.html_t("/trabajador/bitacora?q=DESCUENTO"))
        for p in ("abc", "-5", "99999", "0", ""):
            self.assertEqual(self.t.get("/trabajador/bitacora", query_string={"pagina": p}).status_code, 200, p)
        self.assertIn("No hay eventos", self.html_t("/trabajador/bitacora?q=zzzzzz"))
        self.assertEqual(self.t.get("/trabajador/bitacora", query_string={"q": "'; DROP TABLE bitacora;--"}).status_code, 200)

    def test_paginacion_con_mas_de_100_eventos(self):
        con = conectar(self.db)
        for i in range(250):
            con.execute("INSERT INTO bitacora(fecha,actor,accion,objeto,resultado) VALUES ('2026-11-10T09:00:00','sistema','PRUEBA',?,'OK')", (f"obj:{i}",))
        con.close()
        p1 = self.html_t("/trabajador/bitacora?accion=PRUEBA")
        self.assertIn("250 evento(s) · página 1 de 3", p1)
        self.assertEqual(p1.count("<code>PRUEBA</code>"), 100)
        self.assertEqual(self.html_t("/trabajador/bitacora?accion=PRUEBA&pagina=3").count("<code>PRUEBA</code>"), 50)
        self.assertIn("página 3 de 3", self.html_t("/trabajador/bitacora?accion=PRUEBA&pagina=999"))

    def test_nunca_aparecen_contrasenas(self):
        self.login("cliente1@demo.pe", "mala-clave-visible", c=self.app.test_client())
        h = self.html_t("/trabajador/bitacora")
        self.assertNotIn("mala-clave-visible", h)
        self.assertNotIn(PW, h)
        self.assertNotIn("pbkdf2", h)


if __name__ == "__main__":
    import unittest
    unittest.main()
