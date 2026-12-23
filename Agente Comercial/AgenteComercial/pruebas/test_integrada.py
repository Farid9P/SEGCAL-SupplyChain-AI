"""Regresiones de la demostración integrada."""
from app import motor_reglas as motor
from pruebas.test_web import Web, ASESOR_EMAIL


class TestIntegrada(Web):
    def test_precio_neto_y_bloqueo_incompleto(self):
        self.assertEqual(motor.unitario_neto("23.00", 3), 22.31)
        self.assertFalse(motor.cerrar_parcial_verificado(
            None, 1, "PED-0001", {"verificacion": {"estado": "PENDIENTE"}}))

    def test_contador_para_asesor(self):
        self.login(ASESOR_EMAIL)
        r = self.c.get("/avisos/contador")
        self.assertEqual(r.status_code, 200)
        self.assertIsInstance(r.json["total"], int)
        self.assertEqual(r.headers["Cache-Control"], "no-store")
