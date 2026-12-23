"""Entrada exclusiva de Compose. El acceso del anfitrión se publica en loopback."""
import os
from pathlib import Path
from secrets import token_urlsafe

from werkzeug.middleware.dispatcher import DispatcherMiddleware
from werkzeug.serving import run_simple

from mantenimiento.web import crear_app


def preparar_token():
    destino = Path("/enlace/token")
    token = os.environ.get("MANTENIMIENTO_LOGISTICA_TOKEN", "").strip() or token_urlsafe(32)
    temporal = destino.with_suffix(".tmp")
    temporal.write_text(token, encoding="utf8")
    temporal.chmod(0o600)
    temporal.replace(destino)
    return token


if __name__ == "__main__":
    app = crear_app(LOGISTICA_TOKEN=preparar_token())
    # El prefijo también se aplica a las redirecciones y a los recursos de Flask.
    run_simple("0.0.0.0", 5002, DispatcherMiddleware(app, {"/mantenimiento": app}), threaded=True)
