"""Conversación local entre cuentas de clientes y el equipo asesor.

Estos mensajes no se envían a OpenAI ni se mezclan con el historial del copiloto.
"""
from datetime import datetime

from .bitacora import registrar
from .db import CORREO_CLIENTE_SQL

MAX_TEXTO = 1000
MAX_HISTORIAL = 100


def cliente_con_portal(conn, cliente_id):
    fila = conn.execute(
        f"SELECT c.id,c.empresa,c.representante,c.archivado,u.id AS usuario_id,{CORREO_CLIENTE_SQL} AS email "
        "FROM clientes c JOIN usuarios u ON u.id=c.usuario_id "
        "WHERE c.id=? AND c.es_visitante=0 AND u.rol='cliente' AND u.activo=1",
        (cliente_id,),
    ).fetchone()
    return dict(fila) if fila else None


def enviar(conn, cliente_id, autor_id, autor_rol, texto, ahora=None):
    if autor_rol not in ("cliente", "asesor"):
        return {"ok": False, "motivo": "ROL_INVALIDO"}
    cliente = cliente_con_portal(conn, cliente_id)
    if not cliente:
        return {"ok": False, "motivo": "CLIENTE_NO_DISPONIBLE"}
    if autor_rol == "cliente" and cliente["usuario_id"] != autor_id:
        return {"ok": False, "motivo": "AUTOR_NO_DISPONIBLE"}
    if not conn.execute("SELECT 1 FROM usuarios WHERE id=? AND rol=? AND activo=1",
                        (autor_id, autor_rol)).fetchone():
        return {"ok": False, "motivo": "AUTOR_NO_DISPONIBLE"}
    if not isinstance(texto, str):
        return {"ok": False, "motivo": "MENSAJE_INVALIDO"}
    texto = "".join(c for c in texto if c == "\n" or c == "\t" or c.isprintable()).strip()
    if not texto:
        return {"ok": False, "motivo": "MENSAJE_VACIO"}
    if len(texto) > MAX_TEXTO:
        return {"ok": False, "motivo": "MENSAJE_DEMASIADO_LARGO"}
    ahora = ahora or datetime.now().replace(microsecond=0)
    fecha = ahora.isoformat(timespec="seconds")
    cur = conn.execute(
        "INSERT INTO mensajes_cliente_asesor(cliente_id,autor_id,autor_rol,texto,fecha) VALUES (?,?,?,?,?)",
        (cliente_id, autor_id, autor_rol, texto, fecha),
    )
    mensaje_id = cur.lastrowid
    # La bitácora acredita el acto sin copiar el contenido del mensaje ni datos personales.
    registrar(conn, f"{autor_rol}:{autor_id}", "MENSAJE_CLIENTE_ASESOR", f"cliente:{cliente_id}", "OK",
              {"mensaje_id": mensaje_id, "autor_rol": autor_rol}, ahora)
    return {"ok": True, "mensaje_id": mensaje_id, "fecha": fecha}


def historial(conn, cliente_id, limite=MAX_HISTORIAL):
    limite = min(max(int(limite), 1), MAX_HISTORIAL)
    filas = conn.execute(
        "SELECT id,autor_id,autor_rol,texto,fecha,leido FROM mensajes_cliente_asesor "
        "WHERE cliente_id=? ORDER BY id DESC LIMIT ?", (cliente_id, limite)
    ).fetchall()
    return [dict(f) for f in reversed(filas)]


def marcar_leidos(conn, cliente_id, lector_rol):
    if lector_rol not in ("cliente", "asesor"):
        return 0
    remitente = "asesor" if lector_rol == "cliente" else "cliente"
    cur = conn.execute(
        "UPDATE mensajes_cliente_asesor SET leido=1 WHERE cliente_id=? AND autor_rol=? AND leido=0",
        (cliente_id, remitente),
    )
    return cur.rowcount


def hilos_asesor(conn, q="", limite=100):
    limite = min(max(int(limite), 1), 200)
    q = (q or "").strip()[:60]
    patron = f"%{q}%"
    filas = conn.execute(
        f"""SELECT c.id AS cliente_id,c.empresa,c.representante,{CORREO_CLIENTE_SQL} AS email,MAX(m.fecha) AS ultima,
                  COUNT(m.id) AS total,
                  SUM(CASE WHEN m.autor_rol='cliente' AND m.leido=0 THEN 1 ELSE 0 END) AS sin_leer
           FROM mensajes_cliente_asesor m JOIN clientes c ON c.id=m.cliente_id
           JOIN usuarios u ON u.id=c.usuario_id
           WHERE u.rol='cliente' AND u.activo=1 AND c.es_visitante=0
             AND (?='' OR c.empresa LIKE ? OR c.representante LIKE ? OR ({CORREO_CLIENTE_SQL}) LIKE ?)
           GROUP BY c.id,c.empresa,c.representante,email
           ORDER BY MAX(m.fecha) DESC,c.id DESC LIMIT ?""",
        (q, patron, patron, patron, limite),
    ).fetchall()
    return [dict(f) for f in filas]


def mensajes_sin_leer(conn, asesor_id):
    return conn.execute(
        "SELECT COUNT(*) AS n FROM mensajes_cliente_asesor m "
        "JOIN clientes c ON c.id=m.cliente_id JOIN usuarios u ON u.id=c.usuario_id "
        "WHERE m.autor_rol='cliente' AND m.leido=0 AND u.rol='cliente' AND u.activo=1 "
        "AND EXISTS (SELECT 1 FROM usuarios a WHERE a.id=? AND a.rol='asesor' AND a.activo=1)",
        (asesor_id,),
    ).fetchone()["n"]
