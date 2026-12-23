"""Recepción física independiente de la salida de almacén."""
from datetime import timedelta
from unittest.mock import MagicMock
import pytest
from backend import main


@pytest.mark.parametrize("saldo,desfase,autoriza,resultado", [
    (1, 0, True, 409), (0, -1, True, 400), (0, 1, True, 400),
    (0, 0, False, 400), (0, 0, True, 200),
])
def test_confirmar_entrega(monkeypatch, saldo, desfase, autoriza, resultado):
    hoy = main.config.ahora().date()
    pedido = dict(id_orden="2026-910101", saldo_total=saldo,
                  guias=[dict(fecha_traslado=hoy)], trazabilidad_comercial={"pedido": "PED-0001"})
    monkeypatch.setattr(main, "conexion", MagicMock())
    monkeypatch.setattr(main.datos, "resolver_orden", lambda *_: pedido["id_orden"])
    monkeypatch.setattr(main.datos, "cargar_pedidos", lambda *_: [pedido])
    auditoria = MagicMock()
    monkeypatch.setattr(main, "anotar", auditoria)
    datos = dict(oc=pedido["id_orden"], confirmar=autoriza, operador="Prueba",
                 fecha=(hoy + timedelta(days=desfase)).isoformat())
    if resultado == 200:
        assert "registrada" in main.confirmar_entrega(datos)["mensaje"]
        auditoria.assert_called_once()
    else:
        with pytest.raises(main.HTTPException) as fallo:
            main.confirmar_entrega(datos)
        assert fallo.value.status_code == resultado
        auditoria.assert_not_called()
