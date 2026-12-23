"""Disponibilidad al despachar y consumo incremental de los avisos internos."""
import json
import os
from pathlib import Path
import re

import httpx

from .basedatos import anotar, conexion

URL = os.getenv("MANTENIMIENTO_URL", "").rstrip("/")
TIPOS = {"vehiculo_no_disponible", "vehiculo_operativo", "vehiculo_placa_actualizada"}


class SinConexion(Exception):
    """La flota no pudo verificarse de forma segura."""


def consultar(ruta):
    try:
        archivo = os.getenv("MANTENIMIENTO_TOKEN_ARCHIVO")
        token = Path(archivo).read_text(encoding="utf8").strip() if archivo else os.getenv("MANTENIMIENTO_LOGISTICA_TOKEN")
        if not URL or not token:
            raise SinConexion
        respuesta = httpx.get(URL + "/api/logistica/" + ruta, timeout=2.5, trust_env=False,
                              headers={"Host": "localhost", "Authorization": "Bearer " + token})
        if respuesta.status_code == 404 and ruta.startswith("vehiculos/"):
            return None
        respuesta.raise_for_status()
        contenido = respuesta.json()
        if not isinstance(contenido, dict):
            raise SinConexion
        return contenido
    except (OSError, httpx.HTTPError, ValueError) as exc:
        raise SinConexion from exc


def validar_ficha(ficha):
    if (not isinstance(ficha, dict) or not isinstance(ficha.get("placa"), str)
            or not re.fullmatch("[A-Z0-9]{3,16}", ficha["placa"])
            or not isinstance(ficha.get("estado"), str)
            or ficha.get("disponible") is not (ficha["estado"] == "OPERATIVO")):
        raise SinConexion
    return ficha


def confirmar_placa(valor):
    placa = re.sub(r"[- ]", "", str(valor or "")).upper()
    if not re.fullmatch("[A-Z0-9]{3,16}", placa):
        raise ValueError("Selecciona una placa registrada en Mantenimiento.")
    ficha = consultar("vehiculos/" + placa)
    if ficha is None:
        raise ValueError("Placa desconocida. Actualiza la flota y elige otro vehículo.")
    if validar_ficha(ficha)["placa"] != placa:
        raise SinConexion
    if not ficha["disponible"]:
        raise ValueError(f"El vehículo {placa} no está disponible. Selecciona otra placa o reprograma la entrega.")
    return placa


def sincronizar():
    # MAX(id) avanza solo al confirmar el lote. Los reintentos no duplican avisos.
    with conexion() as conn:
        cursor = conn.execute("SELECT COALESCE(MAX(id),0) AS ultimo FROM avisos_flota").fetchone()["ultimo"]
    lote = consultar(f"avisos?despues_de={cursor}&limite=100").get("avisos")
    if not isinstance(lote, list):
        raise SinConexion
    if not lote:
        return
    with conexion() as conn:
        for aviso in lote:
            if (not isinstance(aviso, dict) or type(aviso.get("id")) is not int or aviso["id"] <= cursor
                    or aviso.get("tipo") not in TIPOS or not isinstance(aviso.get("placa"), str)):
                raise SinConexion
            cursor = aviso["id"]
            cambio = conn.execute("INSERT INTO avisos_flota(id,contenido) VALUES (%s,%s::jsonb) ON CONFLICT DO NOTHING",
                                  (cursor, json.dumps(aviso)))
            if cambio.rowcount:
                anotar(conn, "aviso_mantenimiento", f"{cursor} · {aviso['placa']} · {aviso['tipo']}", "sistema")


def resumen():
    with conexion() as conn:
        avisos = [r["contenido"] for r in conn.execute(
            "SELECT contenido FROM avisos_flota ORDER BY id DESC LIMIT 12").fetchall()]
    try:
        fichas = consultar("vehiculos").get("vehiculos")
        if not isinstance(fichas, list):
            raise SinConexion
        vehiculos = [validar_ficha(v) for v in fichas]
    except SinConexion:
        return {"conectado": False, "vehiculos": [], "avisos": avisos}
    return {"conectado": True, "vehiculos": vehiculos, "avisos": avisos}
