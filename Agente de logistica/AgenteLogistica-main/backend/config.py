"""Configuración leída de variables de entorno (.env)."""
import os
from datetime import date, datetime
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

TZ = ZoneInfo("America/Lima")

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://segcal:segcal@localhost:5432/segcal")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_CHAT_MODEL = os.getenv("OPENAI_CHAT_MODEL", "").strip() or "gpt-4.1-mini"
OPENAI_TIMEOUT = float(os.getenv("OPENAI_TIMEOUT", "20"))

DIAS_AVISO = int(os.getenv("DIAS_AVISO", "2"))                       # [PENDIENTE] confirmar
HORAS_INVENTARIO_DESACTUALIZADO = int(os.getenv("HORAS_INVENTARIO_DESACTUALIZADO", "48"))  # [PENDIENTE]
FECHA_SIMULADA = os.getenv("FECHA_SIMULADA", "").strip()
EXIGIR_PEDIDO_COMERCIAL = os.getenv("PC4_EXIGIR_PEDIDO_COMERCIAL") == "1"

ALERTAS_HORA = os.getenv("ALERTAS_HORA", "08:00")
WHATSAPP_MODO = os.getenv("WHATSAPP_MODO", "simulado").lower()
WHATSAPP_DESTINO = os.getenv("WHATSAPP_DESTINO", "").strip()
TWILIO_ACCOUNT_SID = os.getenv("TWILIO_ACCOUNT_SID", "")
TWILIO_AUTH_TOKEN = os.getenv("TWILIO_AUTH_TOKEN", "")
TWILIO_WHATSAPP_FROM = os.getenv("TWILIO_WHATSAPP_FROM", "whatsapp:+14155238886")
META_TOKEN = os.getenv("META_TOKEN", "")
META_PHONE_NUMBER_ID = os.getenv("META_PHONE_NUMBER_ID", "")
META_TEMPLATE = os.getenv("META_TEMPLATE", "alerta_logistica")
META_TEMPLATE_LANG = os.getenv("META_TEMPLATE_LANG", "es")


def hoy() -> date:
    """Fecha 'de hoy'. Si FECHA_SIMULADA está definida se usa esa (datos de agosto)."""
    if FECHA_SIMULADA:
        return date.fromisoformat(FECHA_SIMULADA)
    return datetime.now(TZ).date()


def ahora() -> datetime:
    return datetime.now(TZ)

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
