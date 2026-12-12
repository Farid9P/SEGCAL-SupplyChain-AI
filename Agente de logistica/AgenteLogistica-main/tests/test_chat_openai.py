from unittest import TestCase
from unittest.mock import Mock, patch

from backend import chat_openai, documentos
from sie_documentos import ErrorOpenAI


def consultar_pedido(numero_oc: str) -> dict:
    return {"pedido": numero_oc, "estado": "Despachado"}


class PruebasChatOpenAI(TestCase):
    def test_consulta_y_devuelve_respuesta_con_datos_del_pedido(self):
        llamada = {"type": "function_call", "name": "consultar_pedido", "call_id": "llamada", "id": "fc_prueba",
                   "arguments": '{"numero_oc":"2026-002398"}'}
        respuesta = {"type": "message", "content": [{"type": "output_text", "text": "Pedido despachado."}]}
        api = Mock(side_effect=[[llamada], [respuesta]])
        with patch.object(chat_openai.herramientas, "HERRAMIENTAS", [consultar_pedido]):
            resultado = chat_openai.chat("¿Dónde está la OC?", [{"rol": "usuario", "texto": "Hola"}], api)
        self.assertEqual(resultado, "Pedido despachado.")
        primera, segunda = api.call_args_list
        self.assertEqual(primera.args[3][0]["role"], "user")
        self.assertEqual(primera.kwargs["herramientas"][0]["name"], "consultar_pedido")
        self.assertEqual(segunda.args[3][-1]["call_id"], "llamada")
        self.assertNotIn("id", segunda.args[3][-2])
        self.assertIn("2026-002398", segunda.args[3][-1]["output"])

    def test_reintenta_con_otro_modelo_solo_si_el_proyecto_no_tiene_acceso(self):
        respuesta = {"type": "message", "content": [{"type": "output_text", "text": "Resultado de prueba"}]}
        api = Mock(side_effect=[ErrorOpenAI("modelo", "Modelo no disponible"), [respuesta]])
        with patch.object(chat_openai.config, "OPENAI_CHAT_MODEL", "gpt-5-mini"):
            self.assertEqual(chat_openai.chat("Ver agenda", [], api), "Resultado de prueba")
        self.assertEqual([llamada.args[1] for llamada in api.call_args_list], ["gpt-5-mini", "gpt-4.1-mini"])

    def test_rechaza_acciones_fuera_de_lista_y_argumentos_invalidos(self):
        funciones = {"consultar_pedido": consultar_pedido}
        for nombre, argumentos in (
            ("guardar_guia", "{}"), ("consultar_pedido", '{"numero_oc":50}'), ("consultar_pedido", "{}"),
        ):
            with self.subTest(nombre=nombre, argumentos=argumentos):
                self.assertIn("error", chat_openai.consultar({"name": nombre, "arguments": argumentos}, funciones))

    def test_oc_y_guia_mantienen_referencia_y_revision(self):
        item = {"id_producto": "SKU-01", "descripcion": "Guante M", "cantidad": 10,
                "unidad": "PAR", "precio_unitario": 25, "campos_dudosos": ["precio_unitario"]}
        oc = documentos.normalizar_oc({"numero_oc": "2398", "fecha_orden": "2026-12-10",
                                      "fecha_entrega": "2026-12-11", "items": [item],
                                      "campos_dudosos": ["nombre_cliente"]})
        guia = documentos.normalizar_guia({"id_guia": "T001-01", "observaciones": "OC 2398",
                                           "fecha_emision": "2026-12-10", "fecha_traslado": "2026-12-11",
                                           "items": [item]})
        self.assertEqual((oc["id_orden"], guia["id_orden"]), ("2026-002398", "2026-002398"))
        self.assertIn("cliente_nombre", oc["dudosos"])
        self.assertIn("precio", oc["items"][0]["dudosos"])
        self.assertEqual(guia["items"][0]["cantidad"], 10)
