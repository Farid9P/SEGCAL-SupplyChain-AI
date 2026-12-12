"""Avisos privados para las cuentas internas de asesoría y supervisión."""
from datetime import datetime

ROLES_INTERNOS = ("asesor", "supervisor")


def crear_para_usuario(conn, usuario_id, tipo, titulo, mensaje, objeto_tipo="", objeto_id=None,
                       cliente_id=None, ahora=None):
    if not usuario_id:
        return
    ahora = ahora or datetime.now().replace(microsecond=0)
    fecha = ahora.isoformat(timespec="seconds")
    conn.execute("INSERT INTO notificaciones_internas(usuario_id,cliente_id,tipo,titulo,mensaje,objeto_tipo,objeto_id,creada) "
                 "SELECT id,?,?,?,?,?,?,? FROM usuarios WHERE id=? AND rol IN ('asesor','supervisor') AND activo=1",
                 (cliente_id, tipo[:60], titulo[:120], mensaje[:500], objeto_tipo[:40], objeto_id, fecha, usuario_id))


def crear_para_rol(conn, rol, tipo, titulo, mensaje, objeto_tipo="", objeto_id=None,
                    cliente_id=None, ahora=None):
    if rol not in ROLES_INTERNOS:
        return
    usuarios = conn.execute("SELECT id FROM usuarios WHERE rol=? AND activo=1", (rol,)).fetchall()
    for usuario in usuarios:
        crear_para_usuario(conn, usuario["id"], tipo, titulo, mensaje, objeto_tipo,
                           objeto_id, cliente_id, ahora)


def crear_si_no_leida(conn, rol, cliente_id, tipo, titulo, mensaje, objeto_tipo="cliente",
                      objeto_id=None, ahora=None):
    """Evita repetir una alerta mientras el destinatario aún tiene la anterior sin leer."""
    if rol not in ROLES_INTERNOS:
        return
    usuarios = conn.execute("SELECT id FROM usuarios WHERE rol=? AND activo=1", (rol,)).fetchall()
    for usuario in usuarios:
        existe = conn.execute("SELECT 1 FROM notificaciones_internas WHERE usuario_id=? AND cliente_id=? "
                               "AND tipo=? AND leida=0 LIMIT 1", (usuario["id"], cliente_id, tipo)).fetchone()
        if not existe:
            crear_para_usuario(conn, usuario["id"], tipo, titulo, mensaje, objeto_tipo,
                               objeto_id, cliente_id, ahora)


def listar(conn, usuario_id, limite=100):
    limite = min(max(int(limite), 1), 200)
    return [dict(r) for r in conn.execute(
        "SELECT n.*, c.empresa FROM notificaciones_internas n "
        "LEFT JOIN clientes c ON c.id=n.cliente_id WHERE n.usuario_id=? "
        "ORDER BY n.creada DESC,n.id DESC LIMIT ?", (usuario_id, limite)).fetchall()]


def no_leidas(conn, usuario_id):
    return conn.execute("SELECT COUNT(*) n FROM notificaciones_internas WHERE usuario_id=? AND leida=0",
                        (usuario_id,)).fetchone()["n"]


def marcar_todas_leidas(conn, usuario_id):
    conn.execute("UPDATE notificaciones_internas SET leida=1 WHERE usuario_id=? AND leida=0", (usuario_id,))


def marcar_leida(conn, usuario_id, notificacion_id):
    fila = conn.execute("SELECT * FROM notificaciones_internas WHERE id=? AND usuario_id=?",
                        (notificacion_id, usuario_id)).fetchone()
    if not fila:
        return None
    conn.execute("UPDATE notificaciones_internas SET leida=1 WHERE id=? AND usuario_id=?",
                 (notificacion_id, usuario_id))
    return dict(fila)
