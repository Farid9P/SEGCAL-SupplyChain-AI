"""Persistencia y configuración del modo local."""
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

RAIZ = Path(__file__).resolve().parent.parent
LIMA = ZoneInfo("America/Lima")

ESQUEMA = """
CREATE TABLE IF NOT EXISTS ajustes (clave TEXT PRIMARY KEY, valor TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS activos (
    id INTEGER PRIMARY KEY, codigo TEXT NOT NULL UNIQUE COLLATE NOCASE, nombre TEXT NOT NULL,
    tipo TEXT NOT NULL CHECK(tipo IN ('VEHICULO','ESTANTERIA')), identificacion TEXT NOT NULL,
    ubicacion TEXT NOT NULL, modalidad TEXT NOT NULL, responsable TEXT NOT NULL, fecha_alta TEXT NOT NULL,
    fecha_baja TEXT, motivo_baja TEXT, responsable_baja TEXT
);
CREATE TABLE IF NOT EXISTS niveles (
    activo_id INTEGER NOT NULL REFERENCES activos(id), codigo TEXT NOT NULL COLLATE NOCASE,
    posiciones INTEGER NOT NULL CHECK(posiciones>0), PRIMARY KEY(activo_id,codigo)
);
CREATE TABLE IF NOT EXISTS planes (
    id INTEGER PRIMARY KEY, activo_id INTEGER NOT NULL REFERENCES activos(id), nivel TEXT, tarea TEXT NOT NULL,
    frecuencia INTEGER NOT NULL CHECK(frecuencia>0), proxima TEXT NOT NULL, responsable TEXT NOT NULL,
    habilitado INTEGER NOT NULL DEFAULT 1 CHECK(habilitado IN (0,1)),
    FOREIGN KEY(activo_id,nivel) REFERENCES niveles(activo_id,codigo)
);
CREATE TABLE IF NOT EXISTS averias (
    id INTEGER PRIMARY KEY, activo_id INTEGER NOT NULL REFERENCES activos(id), nivel TEXT,
    descripcion TEXT NOT NULL, fecha TEXT NOT NULL, responsable TEXT NOT NULL,
    afecta INTEGER NOT NULL CHECK(afecta IN (0,1)), resuelta_en TEXT,
    FOREIGN KEY(activo_id,nivel) REFERENCES niveles(activo_id,codigo)
);
CREATE TABLE IF NOT EXISTS ordenes (
    id INTEGER PRIMARY KEY, activo_id INTEGER NOT NULL REFERENCES activos(id), nivel TEXT,
    plan_id INTEGER REFERENCES planes(id), averia_id INTEGER REFERENCES averias(id),
    tarea TEXT NOT NULL, responsable TEXT NOT NULL, programada TEXT NOT NULL, estimada TEXT,
    estado TEXT NOT NULL DEFAULT 'PROGRAMADA' CHECK(estado IN ('PROGRAMADA','EN_CURSO','CERRADA','CANCELADA')),
    inicio TEXT, retorno TEXT, trabajo TEXT, resultado TEXT, liberado_por TEXT, motivo_cancelacion TEXT,
    CHECK((plan_id IS NULL) <> (averia_id IS NULL)),
    FOREIGN KEY(activo_id,nivel) REFERENCES niveles(activo_id,codigo)
);
CREATE UNIQUE INDEX IF NOT EXISTS orden_abierta_plan ON ordenes(plan_id)
    WHERE plan_id IS NOT NULL AND estado IN ('PROGRAMADA','EN_CURSO');
CREATE UNIQUE INDEX IF NOT EXISTS orden_abierta_averia ON ordenes(averia_id)
    WHERE averia_id IS NOT NULL AND estado IN ('PROGRAMADA','EN_CURSO');
CREATE TABLE IF NOT EXISTS historial (
    id INTEGER PRIMARY KEY, activo_id INTEGER NOT NULL REFERENCES activos(id), fecha TEXT NOT NULL,
    evento TEXT NOT NULL, referencia TEXT NOT NULL, anterior TEXT NOT NULL, nuevo TEXT NOT NULL,
    anteriores INTEGER, habilitadas INTEGER, responsable TEXT NOT NULL, motivo TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS historial_activo ON historial(activo_id,id);
CREATE TABLE IF NOT EXISTS avisos_vehiculos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tipo TEXT NOT NULL,
    codigo TEXT NOT NULL,
    placa TEXT NOT NULL,
    placa_anterior TEXT,
    estado TEXT NOT NULL,
    referencia TEXT NOT NULL,
    fecha TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS adjuntos (
    id INTEGER PRIMARY KEY, referencia TEXT NOT NULL, nombre TEXT NOT NULL, mime TEXT NOT NULL,
    contenido BLOB NOT NULL, fecha TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS adjuntos_referencia ON adjuntos(referencia);
CREATE TABLE IF NOT EXISTS mensajes (
    id INTEGER PRIMARY KEY, conversacion TEXT NOT NULL, rol TEXT NOT NULL,
    texto TEXT NOT NULL, enlaces TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS mensajes_conversacion ON mensajes(conversacion,id);
"""


def ahora():
    return datetime.now(LIMA)


def configuracion():
    variables = {}
    ruta = RAIZ / ".env"
    if ruta.is_file():
        for linea in ruta.read_text(encoding="utf-8-sig").splitlines():
            clave, igual, valor = linea.strip().partition("=")
            if igual and not clave.startswith("#"):
                variables[clave.strip()] = valor.strip().strip('"').strip("'")

    def dato(clave, defecto):
        return os.getenv(clave, variables.get(clave, defecto))

    ruta_db = Path(dato("MANTENIMIENTO_DB", "data/mantenimiento.sqlite3"))
    try:
        timeout_ia = max(2.0, min(10.0, float(dato("IA_TIMEOUT", "6"))))
    except ValueError:
        timeout_ia = 6.0
    return {
        "ESTANTERIAS": dato("MANTENIMIENTO_ESTANTERIAS_HABILITADAS", "true").lower() in ("1", "true", "si", "sí"),
        "DATOS_DEMO": dato("MANTENIMIENTO_DATOS_DEMO", "true").lower() in ("1", "true", "si", "sí"),
        "PUERTO": int(dato("MANTENIMIENTO_PUERTO", "5002")),
        "DB": RAIZ / ruta_db,
        "LOGISTICA_TOKEN": dato("MANTENIMIENTO_LOGISTICA_TOKEN", "").strip(),
        "MODO_IA": dato("MODO_IA", "reglas").strip().lower(),
        "GEMINI_API_KEY": dato("GEMINI_API_KEY", "").strip(),
        "GEMINI_MODEL": dato("GEMINI_MODEL", "").strip() or "gemini-3.5-flash-lite",
        "OPENAI_API_KEY": dato("OPENAI_API_KEY", "").strip(),
        "OPENAI_CHAT_MODEL": dato("OPENAI_CHAT_MODEL", "").strip() or "gpt-5-mini",
        "IA_TIMEOUT": timeout_ia,
    }


def conectar(ruta):
    conexion = sqlite3.connect(ruta, isolation_level=None, timeout=8)
    conexion.row_factory = sqlite3.Row
    conexion.execute("PRAGMA foreign_keys=ON")
    return conexion


@contextmanager
def transaccion(conexion):
    conexion.execute("BEGIN IMMEDIATE")
    try:
        yield
        conexion.commit()
    except BaseException:
        conexion.rollback()
        raise


def preparar(conexion, demo):
    conexion.executescript(ESQUEMA)
    with transaccion(conexion):
        columnas = {fila["name"] for fila in conexion.execute("PRAGMA table_info(activos)")}
        if "placa" not in columnas:
            conexion.execute("ALTER TABLE activos ADD COLUMN placa TEXT")
        conexion.execute("CREATE UNIQUE INDEX IF NOT EXISTS activos_placa ON activos(placa) WHERE placa IS NOT NULL")
        if not demo:
            return
        marca = conexion.execute("INSERT OR IGNORE INTO ajustes VALUES ('demo_v1','1')").rowcount
        if not marca or conexion.execute("SELECT 1 FROM activos LIMIT 1").fetchone():
            return
        fecha = ahora().date()
        hoy = fecha.isoformat()
        registros = [
            ("TR-01", "Vehículo de reparto", "VEHICULO", "DEMO-01", "Zona de despacho", "PROPIO", "Equipo operativo", hoy, "PC4DEMO"),
            ("EST-01", "Estantería de despacho", "ESTANTERIA", "Zona A", "Almacén principal", "PROPIO", "Equipo operativo", hoy, None),
        ]
        if os.getenv("PC4_VEHICULO_RESPALDO") == "1":
            registros.append(("TR-02", "Unidad de respaldo", "VEHICULO", "DEMO-02", "Zona de despacho",
                              "PROPIO", "Equipo operativo", hoy, "PC4RESP"))
        conexion.executemany("""
            INSERT INTO activos(codigo,nombre,tipo,identificacion,ubicacion,modalidad,responsable,fecha_alta,placa)
            VALUES (?,?,?,?,?,?,?,?,?)
        """, registros)
        rack = conexion.execute("SELECT id FROM activos WHERE codigo='EST-01'").fetchone()["id"]
        vehiculo = conexion.execute("SELECT id FROM activos WHERE codigo='TR-01'").fetchone()["id"]
        conexion.executemany("INSERT INTO niveles VALUES (?,?,4)", [(rack, nivel) for nivel in ("N1", "N2", "N3")])
        conexion.executemany("""INSERT INTO planes(activo_id,tarea,frecuencia,proxima,responsable)
                                 VALUES (?,?,?,?,?)""", [
            (vehiculo, "Revisión preventiva de la unidad de reparto", 30,
             (fecha + timedelta(days=3)).isoformat(), "Equipo operativo"),
            (rack, "Revisión planificada de las posiciones de almacenamiento", 60,
             (fecha + timedelta(days=5)).isoformat(), "Equipo operativo"),
        ])
