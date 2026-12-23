"""Pruebas de las reglas de negocio (no necesitan base de datos ni OpenAI)."""
from datetime import date

from backend import reglas as r

HOY = date(2026, 8, 10)


def test_id_orden():
    assert r.construir_id_orden("2393", 2026) == "2026-002393"
    assert r.numero_oc("Entrega según OC 2393 - almacén") == "2393"
    assert r.numero_oc("O.C. N° 45") == "45"
    assert r.numero_oc("sin orden") is None


def test_estado_y_alertas():
    v = date(2026, 8, 12)
    assert r.estado_pedido(HOY, v, 0, 10) == r.ESTADO_PENDIENTE
    assert r.estado_pedido(date(2026, 8, 13), v, 0, 10) == r.ESTADO_VENCIDO
    assert r.estado_pedido(HOY, v, 1, 5) == r.ESTADO_PARCIAL
    assert r.estado_pedido(HOY, v, 2, 0) == r.ESTADO_COMPLETO
    assert r.nivel_alerta(HOY, date(2026, 8, 12), r.ESTADO_PENDIENTE, 2) == "Aviso"
    assert r.nivel_alerta(HOY, date(2026, 8, 13), r.ESTADO_PENDIENTE, 2) is None
    assert r.nivel_alerta(HOY, HOY, r.ESTADO_PENDIENTE, 2) == "Urgente"
    assert r.nivel_alerta(HOY, date(2026, 8, 5), r.ESTADO_VENCIDO, 2) == "Vencido"
    assert r.nivel_alerta(HOY, v, r.ESTADO_PARCIAL, 2) == "Seguimiento"
    assert r.nivel_alerta(HOY, v, r.ESTADO_COMPLETO, 2) is None


def test_estado_stock():
    assert r.estado_stock(0, 10) == "SIN STOCK"
    assert r.estado_stock(5, 10) == "REPONER"
    assert r.estado_stock(10, 10) == "OK"


def test_fecha_limite_compra():
    ent = date(2026, 8, 20)
    assert r.evaluar_compra(HOY, ent, 5, 100, 10)["resultado"] == "Hay stock"
    assert r.evaluar_compra(date(2026, 8, 15), ent, 5, 0, 10)["resultado"] == "Pedir hoy"
    assert r.evaluar_compra(HOY, ent, 5, 0, 10)["resultado"].startswith("Pedir antes del 15/08/2026")
    ya = r.evaluar_compra(date(2026, 8, 18), ent, 5, 0, 10)
    assert ya["resultado"] == "Ya no llega a tiempo" and ya["llegada_mas_temprana"] == date(2026, 8, 23)


def test_saldo_con_id_repetido():
    oc = [{"id_producto": "2001", "descripcion": "GUANTE T-M", "cantidad": 20, "unidad": "UND"},
          {"id_producto": "2001", "descripcion": "GUANTE T-L", "cantidad": 10, "unidad": "UND"}]
    guias = [{"id_producto": "2001", "descripcion": "guante t-l", "cantidad": 4}]
    filas, sin = r.calcular_saldo(oc, guias)
    assert not sin and filas[0]["saldo"] == 20 and filas[1]["saldo"] == 6   # clave = ID + descripción


def test_revisar_guia():
    oc = {"id_orden": "2026-002393", "fecha_orden": date(2026, 8, 3), "fecha_vigente": date(2026, 8, 11),
          "cliente_ruc": "111", "cliente_nombre": "ANDINA", "guias": [],
          "items": [{"id_producto": "1001", "descripcion": "CASCO BLANCO", "cantidad": 30, "unidad": "UND"}]}
    guia = {"id_guia": "T1", "fecha_traslado": date(2026, 8, 20), "cliente_ruc": "222", "cliente_nombre": "OTRO",
            "placa": "A", "conductor": "B",
            "items": [{"id_producto": "1001", "descripcion": "CASCO BLANCO", "cantidad": 40},
                      {"id_producto": "9999", "descripcion": "ALGO", "cantidad": 1}]}
    controles = {o["control"] for o in r.revisar_guia(guia, oc, {"T0"})}
    assert {"Cantidad mayor a la pedida", "Artículo que no está en la OC", "Fecha de traslado", "Cliente distinto"} <= controles
    assert "Guía duplicada" in {o["control"] for o in r.revisar_guia(guia, oc, {"T1"})}
    assert r.revisar_guia(guia, None, set())[-1]["control"] == "Orden no encontrada"


def test_guia_acumula_lineas_repetidas_antes_de_comparar_con_el_saldo():
    articulo = {"id_producto": "1001", "descripcion": "CASCO BLANCO"}
    oc = {"items": [{**articulo, "cantidad": 10}]}
    guia = {"items": [{**articulo, "cantidad": 6}, {**articulo, "cantidad": 6}]}
    alertas = r.revisar_guia(guia, oc, set())
    assert any(a["control"] == "Cantidad mayor a la pedida" for a in alertas)


def test_saldo_linea_repetida_en_la_oc():
    oc = [{"id_producto": "3001", "descripcion": "LENTE", "cantidad": 10, "unidad": "UND"},
          {"id_producto": "3001", "descripcion": "LENTE", "cantidad": 10, "unidad": "UND"}]
    filas, _ = r.calcular_saldo(oc, [{"id_producto": "3001", "descripcion": "LENTE", "cantidad": 20}])
    assert sum(x["saldo"] for x in filas) == 0
    filas, _ = r.calcular_saldo(oc, [{"id_producto": "3001", "descripcion": "LENTE", "cantidad": 15}])
    assert [x["saldo"] for x in filas] == [0, 5]


def test_varios_numeros_de_oc():
    assert r.numeros_oc("OC 2393 ATACOCHA") == ["2393"]
    assert r.numeros_oc("OC 2393 Y OC 2401, OC 2393") == ["2393", "2401"]
    assert r.numeros_oc("PROC 55 sin orden") == []


def test_estado_vista_stock_considera_la_demanda():
    from backend import reglas
    assert reglas.estado_vista_stock(0, 5, 0) == "SIN STOCK"          # sin unidades
    assert reglas.estado_vista_stock(3, 5, 5) == "SIN STOCK"          # demanda 5, oferta 3: disponible 0
    assert reglas.estado_vista_stock(40, 5, 38) == "BAJO STOCK"       # disponible 2 < mínimo 5
    assert reglas.estado_vista_stock(4, 5, 0) == "BAJO STOCK"         # stock bajo el mínimo
    assert reglas.estado_vista_stock(40, 5, 5) == "STOCK"
    assert reglas.estado_vista_stock(10, None, 0) == "STOCK"          # sin mínimo definido


def test_pedido_entregado_queda_cerrado():
    from datetime import date
    from backend import reglas
    hoy, vigente = date(2026, 12, 18), date(2026, 12, 18)
    assert reglas.ESTADO_ENTREGADO in reglas.ESTADOS_CERRADOS and reglas.ESTADO_COMPLETO in reglas.ESTADOS_CERRADOS
    assert reglas.nivel_alerta(hoy, vigente, reglas.ESTADO_ENTREGADO) is None          # sin alertas de entrega
    assert reglas.situacion_despacho(False, False, reglas.ESTADO_ENTREGADO) == "Despachado"
