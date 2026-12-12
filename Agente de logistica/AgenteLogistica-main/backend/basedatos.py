"""Conexión a PostgreSQL."""
from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from .config import DATABASE_URL

SCHEMA = Path(__file__).resolve().parent.parent / "db" / "schema.sql"


@contextmanager
def conexion():
    """Abre una conexión; confirma al salir bien y revierte si hay error."""
    with psycopg.connect(DATABASE_URL, row_factory=dict_row, client_encoding="utf8") as conn:
        yield conn


def iniciar():
    """Crea las tablas si no existen (idempotente)."""
    with conexion() as conn:
        conn.execute(SCHEMA.read_text(encoding="utf-8"))


def anotar(conn, accion: str, detalle: str = "", usuario: str = "logistica"):
    """Bitácora: toda escritura queda registrada (quién, qué, cuándo)."""
    conn.execute(
        "INSERT INTO bitacora (usuario, accion, detalle) VALUES (%s, %s, %s)",
        (usuario, accion, detalle),
    )
