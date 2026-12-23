"""Consultas internas de disponibilidad y avisos para Logística."""
import hmac
import re

from flask import Blueprint, current_app, g, request

from .servicio import ErrorRegla

api_logistica = Blueprint("api_logistica", __name__, url_prefix="/api/logistica")


@api_logistica.before_request
def autorizar():
    token = current_app.config["LOGISTICA_TOKEN"]
    if not token:
        return {"error": "INTEGRACION_DESHABILITADA"}, 503
    recibido = request.headers.get("Authorization", "")
    if not hmac.compare_digest(recibido.encode(), f"Bearer {token}".encode()):
        return {"error": "ACCESO_NO_AUTORIZADO"}, 401, {"WWW-Authenticate": "Bearer"}
    # Lee la ficha y su estado sobre la misma instantánea SQLite.
    g.db.execute("BEGIN")


@api_logistica.get("/vehiculos")
def listado():
    return {"vehiculos": g.servicio.vehiculos_logistica()}


@api_logistica.get("/vehiculos/<placa>")
def por_placa(placa):
    try:
        resultado = g.servicio.vehiculo_por_placa(placa)
    except ErrorRegla as error:
        return {"error": "PLACA_INVALIDA", "mensaje": str(error)}, 400
    if resultado is None:
        return {"error": "VEHICULO_NO_ENCONTRADO"}, 404
    return resultado


@api_logistica.get("/avisos")
def avisos():
    cursor = request.args.get("despues_de", "0")
    limite = request.args.get("limite", "100")
    if not re.fullmatch(r"[0-9]{1,19}", cursor) or int(cursor) > 2**63 - 1:
        return {"error": "CURSOR_INVALIDO"}, 400
    if not re.fullmatch(r"[0-9]{1,3}", limite) or not 1 <= int(limite) <= 200:
        return {"error": "LIMITE_INVALIDO"}, 400
    return g.servicio.avisos_vehiculos(int(cursor), int(limite))
