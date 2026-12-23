"""Gemini: (1) lectura de PDF con datos estructurados y (2) chat con herramientas de solo lectura."""
from pathlib import Path

from pydantic import BaseModel

from . import config, herramientas

PROMPTS = Path(__file__).resolve().parent / "prompts"
_cliente = None


class ItemOC(BaseModel):
    id_producto: str
    cantidad: float
    unidad: str
    descripcion: str
    precio_unitario: float
    campos_dudosos: list[str]


class OCExtraida(BaseModel):
    numero_oc: str
    cliente_ruc: str
    nombre_cliente: str
    fecha_orden: str
    fecha_entrega: str
    proveedor_nombre: str
    proveedor_ruc: str
    precios_sin_igv: bool
    subtotal_impreso: float
    igv_impreso: float
    total_impreso: float
    items: list[ItemOC]
    campos_dudosos: list[str]


class ItemGuia(BaseModel):
    id_producto: str
    cantidad: float
    unidad: str
    descripcion: str
    campos_dudosos: list[str]


class GuiaExtraida(BaseModel):
    id_guia: str
    observaciones: str
    cliente_ruc: str
    nombre_cliente: str
    remitente_nombre: str
    remitente_ruc: str
    fecha_emision: str
    fecha_traslado: str
    placa: str
    conductor: str
    items: list[ItemGuia]
    campos_dudosos: list[str]


SISTEMA = """Eres el asistente de Logística de SEGCAL (comercializadora de EPP, Lima).
Ayudas a la persona de Logística a despachar a tiempo y completo (salida) y a abastecerse a tiempo (entrada).
Reglas:
- SmartClic sigue siendo el sistema oficial. Las guías subidas por PDF no descuentan stock; solo el despacho manual registrado por el endpoint lo hace. Las guías que genera el agente son internas, no oficiales.
- Para cualquier dato (pedidos, guías, stock, alertas, proveedores) USA las herramientas. Nunca inventes datos ni fechas.
- Las herramientas son de solo lectura. Para guardar OC/guías, reprogramar o registrar compras, indica que use los botones
  (Subir PDF / Acciones manuales), que piden confirmación.
- Si pide abastecer una OC, usa plan_abastecimiento y explica que para registrar la compra o avisar a Ventas debe usar los botones; el chat no escribe.
- Si pide despachar o registrar la salida de una OC, indica que use el botón «Registrar despacho» (o «Subir PDF» si ya tiene la guía de SmartClic). Gemini no escribe.
- La decisión de qué hacer con un pedido con faltante (esperar o entrega parcial) es del agente de Ventas: solo informa la brecha.
- No hables de facturas (Administración) ni de calidad o seguridad.
- Responde en español, breve y claro; prefiere listas cortas. Las fechas van en dd/mm/aaaa.
- Cuando una herramienta devuelva tablas, resume lo importante en 2-4 líneas (el usuario ya ve la tabla completa)."""


def cliente():
    global _cliente
    if _cliente is None:
        if not config.GEMINI_API_KEY:
            raise RuntimeError("Falta GEMINI_API_KEY en el archivo .env")
        from google import genai

        _cliente = genai.Client(api_key=config.GEMINI_API_KEY)
    return _cliente


def leer_pdf(tipo: str, pdf: bytes) -> dict:
    """PDF -> datos estructurados (dict) con campos dudosos marcados."""
    from google.genai import types

    esquema, archivo = (OCExtraida, "PROMPT_OC.txt") if tipo == "oc" else (GuiaExtraida, "PROMPT_GUIA.txt")
    prompt = (PROMPTS / archivo).read_text(encoding="utf-8")
    resp = cliente().models.generate_content(
        model=config.GEMINI_MODEL,
        contents=[types.Part.from_bytes(data=pdf, mime_type="application/pdf"), prompt],
        config=types.GenerateContentConfig(
            response_mime_type="application/json", response_schema=esquema, temperature=0
        ),
    )
    if resp.parsed is not None:
        return resp.parsed.model_dump()
    return esquema.model_validate_json(resp.text).model_dump()


def chat(mensaje: str, historial: list[dict]) -> str:
    """Conversa con Gemini; él elige herramientas de solo lectura que ejecuta el backend."""
    from google.genai import types

    contenido = []
    for h in historial[-10:]:
        rol = "user" if h.get("rol") == "usuario" else "model"
        contenido.append(types.Content(role=rol, parts=[types.Part(text=str(h.get("texto", "")))]))
    contenido.append(types.Content(role="user", parts=[types.Part(text=mensaje)]))
    resp = cliente().models.generate_content(
        model=config.GEMINI_MODEL,
        contents=contenido,
        config=types.GenerateContentConfig(
            system_instruction=SISTEMA + f"\nFecha de hoy: {config.hoy().strftime('%d/%m/%Y')}.",
            tools=herramientas.HERRAMIENTAS,
            temperature=0.2,
        ),
    )
    return resp.text or "No obtuve respuesta. Prueba con los botones rápidos."
