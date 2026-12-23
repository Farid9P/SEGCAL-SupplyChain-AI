"""Pruebas de las reglas de negocio (no necesitan base de datos ni Gemini)."""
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


def test_plan_abastecimiento_reglas_puras():
    # El stock disponible ya cubre el saldo.
    assert r.cantidad_a_comprar(8, 10, 0) == 0
    # El tránsito cubre todo el faltante.
    assert r.cantidad_a_comprar(8, 0, 8) == 0
    # Compra parcial tras descontar stock disponible y tránsito.
    assert r.cantidad_a_comprar(10, 3, 2) == 5
    # Sin proveedor registrado se representa con plazo cero: no altera una fecha prometida en tránsito.
    assert r.fecha_llegada_propuesta(HOY, 0) == HOY
    assert r.fecha_llegada_propuesta(HOY, 5, date(2026, 8, 14)) == date(2026, 8, 14)
    assert r.fecha_llegada_propuesta(HOY, 5) == date(2026, 8, 15)


def test_cantidad_despachable_y_validar_despacho():
    clave = ("P1", "PRODUCTO")
    saldos, disponibles = {clave: 8}, {clave: 5}
    assert r.cantidad_despachable(8, 10) == 8
    assert r.cantidad_despachable(8, 3) == 3  # parcial por falta de stock
    assert r.cantidad_despachable(8, 0) == 0
    assert r.validar_despacho([{"id_producto": "P1", "descripcion": "Producto", "cantidad": 5}], saldos, disponibles)
    import pytest
    with pytest.raises(ValueError, match="disponible"):
        r.validar_despacho([{"id_producto": "P1", "descripcion": "Producto", "cantidad": 6}], saldos, disponibles)
    with pytest.raises(ValueError, match="saldo"):
        r.validar_despacho([{"id_producto": "P1", "descripcion": "Producto", "cantidad": 9}], saldos, {clave: 10})
    with pytest.raises(ValueError, match="mayor que cero"):
        r.validar_despacho([{"id_producto": "P1", "descripcion": "Producto", "cantidad": 0}], saldos, disponibles)


def test_no_avisar_si_articulos_llegan_en_fecha():
    riesgos = [{"id_producto": "100", "descripcion": "Producto", "resultado": "Pedir antes del"}]
    assert not r.abastecimiento_en_riesgo(riesgos, date(2026, 8, 20), date(2026, 8, 20))
    sin_proveedor = [{"id_producto": "100", "descripcion": "Producto", "resultado": "Sin proveedor registrado"}]
    clave = ("100", "PRODUCTO")
    assert not r.abastecimiento_en_riesgo(sin_proveedor, date(2026, 8, 20), date(2026, 8, 15), {clave: date(2026, 8, 15)})
    assert r.abastecimiento_en_riesgo(riesgos, date(2026, 8, 20), date(2026, 8, 21))
    assert r.abastecimiento_en_riesgo(sin_proveedor, date(2026, 8, 20), date(2026, 8, 15))


def test_producto_exacto_id_repetido_descripcion_distinta():
    candidatos = [
        {"id_producto": "B86025325", "descripcion": "T7", "stock_actual": 1},
        {"id_producto": "B86025325", "descripcion": "T8", "stock_actual": 2},
        {"id_producto": "B86025325", "descripcion": "T9", "stock_actual": 3},
    ]
    assert r.producto_exacto("B86025325", "T8", candidatos) is candidatos[1]
    assert r.producto_exacto("B86025325", "T10", candidatos) is None


def test_texto_aviso_ventas_usa_faltante_y_formatea_enteros():
    texto = r.texto_articulos_faltantes([
        {"id_producto": "A", "descripcion": "Artículo uno", "saldo": 40.0, "faltante": 35.0, "fecha_llegada": date(2026, 8, 15)},
        {"id_producto": "B", "descripcion": "Artículo dos", "saldo": 30.0, "faltante": 15.0, "fecha_llegada": date(2026, 8, 18)},
    ])
    assert texto == "A Artículo uno (35, llega 15/08/2026), B Artículo dos (15, llega 18/08/2026)"


def test_fecha_completa_es_maxima_y_omite_articulos_sin_datos():
    hoy = date(2026, 8, 10)
    llegadas_transito = [date(2026, 8, 18), date(2026, 8, 15)]
    assert r.fecha_completa_abastecimiento([hoy, *llegadas_transito], articulos_sin_datos=1) == date(2026, 8, 18)
    assert r.fecha_completa_abastecimiento([hoy, *llegadas_transito], articulos_sin_llegada=1) is None


def test_avisar_solo_si_fecha_completa_supera_entrega():
    entrega = date(2026, 8, 14)
    assert not r.fecha_posterior_a_entrega(date(2026, 8, 14), entrega)
    assert r.fecha_posterior_a_entrega(date(2026, 8, 18), entrega)
