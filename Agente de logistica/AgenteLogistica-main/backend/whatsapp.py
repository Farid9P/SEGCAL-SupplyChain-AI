"""Notificador de WhatsApp con 3 modos (se elige en .env): simulado, twilio, meta.

Contenido de los mensajes: solo ID de pedido, cliente, fecha y estado. Sin RUC.
"""
import logging

import httpx

from . import config
from .basedatos import anotar

log = logging.getLogger("whatsapp")


def _destinatarios(conn):
    filas = conn.execute("SELECT * FROM destinatarios WHERE activo").fetchall()
    if filas:
        return [r["telefono"] for r in filas]
    return [config.WHATSAPP_DESTINO] if config.WHATSAPP_DESTINO else []


def enviar(conn, texto: str) -> dict:
    """Envía el texto a los destinatarios activos. Devuelve {modo, enviados, errores}."""
    modo = config.WHATSAPP_MODO
    destinos = _destinatarios(conn)
    if modo == "simulado":
        anotar(conn, "whatsapp_simulado", texto)
        return {"modo": modo, "enviados": max(len(destinos), 1), "errores": []}

    enviados, errores = 0, []
    for tel in destinos:
        try:
            if modo == "twilio":
                r = httpx.post(
                    f"https://api.twilio.com/2010-04-01/Accounts/{config.TWILIO_ACCOUNT_SID}/Messages.json",
                    auth=(config.TWILIO_ACCOUNT_SID, config.TWILIO_AUTH_TOKEN),
                    data={"From": config.TWILIO_WHATSAPP_FROM, "To": f"whatsapp:{tel}", "Body": texto},
                    timeout=20,
                )
            elif modo == "meta":
                r = httpx.post(
                    f"https://graph.facebook.com/v21.0/{config.META_PHONE_NUMBER_ID}/messages",
                    headers={"Authorization": f"Bearer {config.META_TOKEN}"},
                    json={
                        "messaging_product": "whatsapp",
                        "to": tel.lstrip("+"),
                        "type": "template",
                        "template": {
                            "name": config.META_TEMPLATE,
                            "language": {"code": config.META_TEMPLATE_LANG},
                            "components": [{"type": "body", "parameters": [
                                {"type": "text", "text": texto.replace("\n", " | ")[:1000]}]}],
                        },
                    },
                    timeout=20,
                )
            else:
                raise ValueError(f"WHATSAPP_MODO desconocido: {modo}")
            r.raise_for_status()
            enviados += 1
        except Exception as e:  # noqa: BLE001
            log.warning("WhatsApp falló para %s: %s", tel, e)
            errores.append(f"{tel}: {e}")
    anotar(conn, f"whatsapp_{modo}", f"enviados={enviados} errores={len(errores)}")
    return {"modo": modo, "enviados": enviados, "errores": errores}
