"""Bitácora de eventos: quién hizo qué, sobre qué objeto y con qué resultado."""
import json
from datetime import datetime


def registrar(conn, actor, accion, objeto, resultado, detalle=None, ahora=None):
    ahora = ahora or datetime.now().replace(microsecond=0)
    conn.execute(
        "INSERT INTO bitacora(fecha, actor, accion, objeto, resultado, detalle) VALUES (?,?,?,?,?,?)",
        (ahora.isoformat(timespec="seconds"), actor, accion, objeto, resultado,
         json.dumps(detalle or {}, ensure_ascii=False)),
    )
