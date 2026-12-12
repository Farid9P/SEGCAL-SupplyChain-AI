from io import BytesIO
import json
from unittest import TestCase
from unittest.mock import patch

from openpyxl import Workbook
from pypdf import PdfWriter

import sie_documentos as s


class DocumentosTests(TestCase):
    def test_pdf_e_imagen_usan_responses_y_esquema(self):
        salida = {"status": "completed", "output": [
            {"type": "reasoning"},
            {"type": "message", "content": [{"type": "output_text", "text": '{"items": []}'}]},
        ]}
        escritor = PdfWriter()
        escritor.add_blank_page(300, 400)
        buffer = BytesIO()
        escritor.write(buffer)
        for nombre, archivo, esperado in [
            ("constancia.pdf", buffer.getvalue(), "input_file"),
            ("orden.png", b"\x89PNG\r\n\x1a\ncontenido-sintetico", "input_image"),
        ]:
            with patch.dict("os.environ", {"OPENAI_API_KEY": "clave-simulada"}), patch(
                "sie_documentos.urlopen", return_value=BytesIO(json.dumps(salida).encode())
            ) as solicitar:
                datos, origen = s.leer_documento("constancia", nombre, archivo)
                request = solicitar.call_args.args[0]
                cuerpo = json.loads(request.data)
                self.assertEqual(origen, "OpenAI")
                self.assertEqual(datos, {"items": []})
                self.assertEqual(request.full_url, "https://api.openai.com/v1/responses")
                self.assertFalse(cuerpo["store"])
                self.assertTrue(cuerpo["text"]["format"]["strict"])
                self.assertEqual(cuerpo["input"][0]["content"][0]["type"], esperado)

    def test_excel_lee_variante_y_precio_localmente(self):
        libro = Workbook()
        libro.active.append(["numero_oc", "fecha_orden", "fecha_entrega", "sku", "descripcion", "cantidad",
                             "unidad", "precio_unitario"])
        libro.active.append(["OC 2398", "2026-12-10", "2026-12-11", "SKU-01", "Guante M", 10, "PAR", 25])
        datos = BytesIO()
        libro.save(datos)
        with patch("sie_documentos.urlopen") as solicitar:
            oc, origen = s.leer_documento("oc", "orden.xlsx", datos.getvalue())
        self.assertIn("lectura local", origen)
        self.assertEqual(oc["items"][0]["id_producto"], "SKU-01")
        self.assertEqual(oc["items"][0]["cantidad"], 10)
        self.assertEqual(oc["items"][0]["precio_unitario"], 25)
        solicitar.assert_not_called()

    def test_respuesta_incompleta_pide_revision(self):
        respuesta = {"status": "incomplete", "output": []}
        with patch.dict("os.environ", {"OPENAI_API_KEY": "clave-simulada"}), patch(
            "sie_documentos.urlopen", return_value=BytesIO(json.dumps(respuesta).encode())
        ):
            with self.assertRaisesRegex(ValueError, "lectura quedó incompleta"):
                s.leer_documento("oc", "orden.png", b"\x89PNG\r\n\x1a\ncontenido-sintetico")
