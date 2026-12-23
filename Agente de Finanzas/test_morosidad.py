"""Estados derivados del vencimiento y los cobros, sin línea ficticia."""
from datetime import date
import unittest
from unittest.mock import patch
from app import situacion_cliente


class TestMorosidad(unittest.TestCase):
    hoy = date(2026, 12, 17)

    def test_sin_factura(self):
        self.assertEqual(situacion_cliente(None, [], self.hoy)["situacion"], "NO_DISPONIBLE")

    def test_saldo_y_vencimiento(self):
        for dia, saldo, esperado in [(16, 10, "MOROSO"), (16, 0, "AL_DIA"), (17, 10, "AL_DIA")]:
            with self.subTest(dia=dia, saldo=saldo), patch("app.c.saldo_factura", return_value=saldo):
                estado = situacion_cliente(None, [{"vencimiento": f"2026-12-{dia}"}], self.hoy)
                self.assertEqual(estado["situacion"], esperado)
                self.assertEqual(estado["linea_credito"], "NO_DISPONIBLE")
