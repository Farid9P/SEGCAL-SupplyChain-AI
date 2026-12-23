"""Controles previos al despacho. Sin credenciales ni servicios externos."""
from unittest.mock import MagicMock
import pytest
from backend import flota, main


def test_placa_normalizada(monkeypatch):
    def leer(ruta):
        assert ruta == "vehiculos/PC4DEMO"
        return dict(placa="PC4DEMO", disponible=True, estado="OPERATIVO")
    monkeypatch.setattr(flota, "consultar", leer)
    assert flota.confirmar_placa("pc4-demo") == "PC4DEMO"


@pytest.mark.parametrize("ficha,error", [
    (None, ValueError),
    (dict(placa="PC4DEMO", disponible=False, estado="BAJA"), ValueError),
    (dict(placa="PC4DEMO", disponible=False, estado="FUERA_SERVICIO"), ValueError),
    (dict(placa="PC4RESP", disponible=True, estado="OPERATIVO"), flota.SinConexion),
    (dict(placa="PC4DEMO", disponible=True, estado="BAJA"), flota.SinConexion),
    ({}, flota.SinConexion),
])
def test_bloqueos(monkeypatch, ficha, error):
    monkeypatch.setattr(flota, "consultar", lambda ruta: ficha)
    with pytest.raises(error):
        flota.confirmar_placa("PC4DEMO")


def test_sin_conexion_no_escribe_guia(monkeypatch):
    db = MagicMock()
    monkeypatch.setattr(main, "conexion", lambda: db)
    monkeypatch.setattr(main.datos, "resolver_orden", lambda *_: "2026-910101")
    articulo = dict(id_producto="A", descripcion="Par", cantidad=2, unidad="PAR")
    cantidades = {("A", "PAR"): 2}
    pedido = dict(fecha_orden=None, saldo=[articulo])
    monkeypatch.setattr(main, "_datos_despacho", lambda *_: (pedido, [], cantidades, cantidades))
    guardar = MagicMock()
    monkeypatch.setattr(main.documentos, "guardar_guia", guardar)
    monkeypatch.setattr(flota, "consultar", MagicMock(side_effect=flota.SinConexion))
    with pytest.raises(main.HTTPException) as exc:
        main.confirmar_despacho(dict(oc="PED-01", placa="PC4DEMO", items=[articulo]))
    assert exc.value.status_code == 503
    guardar.assert_not_called()

    db.__enter__.return_value.execute.assert_any_call(
        "INSERT INTO bitacora (usuario, accion, detalle) VALUES (%s, %s, %s)",
        ("logistica", "bloqueo_flota", "2026-910101|PC4DEMO|sin_conexion"))


def test_historial_privado(monkeypatch):
    monkeypatch.setenv("SIE_ORQUESTADOR_TOKEN", "prueba")
    for orden, auth, codigo in [("2026-910101", "", 401), ("otra", "Bearer prueba", 400)]:
        with pytest.raises(main.HTTPException) as fallo:
            main.historial_operacion(orden, auth)
        assert fallo.value.status_code == codigo
