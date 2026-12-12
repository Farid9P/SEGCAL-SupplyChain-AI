"""Servicio local que coordina la verificación previa a facturación en PC4."""
import argparse
import hmac
import os
import re
from pathlib import Path
from urllib.error import HTTPError

from flask import Flask, abort, request

from sie_pc4 import AgentesHTTP, cargar_mapa, verificar_expediente


MAPA = (Path(__file__).resolve().parent.parent
        / "Agente Comercial/AgenteComercial/data/mapa_productos_logistica.csv")


def crear_app(agentes, mapa, token):
    if not token:
        raise ValueError("Configura SIE_ORQUESTADOR_TOKEN.")
    app = Flask(__name__)

    @app.before_request
    def autorizar():
        if request.endpoint == "estado":
            return
        recibido = request.headers.get("Authorization", "").encode()
        if not hmac.compare_digest(recibido, f"Bearer {token}".encode()):
            abort(401)

    @app.get("/api/estado")
    def estado():
        return {"servicio": "orquestador", "flujo": "pc4"}

    @app.get("/api/pc4/despachos")
    def despachos():
        try:
            return agentes.eventos()
        except (OSError, ValueError):
            return {"error": "Bandeja de Logística no disponible."}, 503

    @app.post("/api/pc4/despachos/<id_evento>/confirmar")
    def confirmar(id_evento):
        try:
            return agentes.confirmar(id_evento)
        except HTTPError as exc:
            if exc.code == 404:
                return {"error": "Despacho no encontrado."}, 404
            return {"error": "Logística no pudo confirmar el despacho."}, 503
        except (OSError, ValueError):
            return {"error": "Logística no pudo confirmar el despacho."}, 503

    @app.get("/api/pc4/expedientes/<orden>")
    def expediente(orden):
        if not re.fullmatch(r"\d{4}-\d{6}", orden):
            abort(400)
        return verificar_expediente(agentes, orden, mapa)

    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--puerto", type=int, default=5011)
    args = parser.parse_args()
    token_orquestador = os.environ.get("SIE_ORQUESTADOR_TOKEN", "").strip()
    token_comercial = os.environ.get("SIE_FINANZAS_TOKEN", "").strip()
    if not token_orquestador or not token_comercial:
        parser.error("Configura SIE_ORQUESTADOR_TOKEN y SIE_FINANZAS_TOKEN.")
    agentes = AgentesHTTP(os.environ.get("SIE_COMERCIAL_URL", "http://127.0.0.1:5000"),
                          os.environ.get("SIE_LOGISTICA_URL", "http://127.0.0.1:8000"), token_comercial)
    crear_app(agentes, cargar_mapa(os.environ.get("SIE_FINANZAS_MAPA", MAPA)), token_orquestador).run(
        host=args.host, port=args.puerto, debug=False
    )
