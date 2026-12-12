"""Consultas y cambios de lectura de las notificaciones del cliente."""


def listar(conn, cliente_id, limite=100):
    limite = min(max(int(limite), 1), 200)
    return [dict(r) for r in conn.execute(
        "SELECT n.*, c.numero, c.version, p.codigo AS pedido_codigo "
        "FROM notificaciones n LEFT JOIN cotizaciones c ON c.id=n.cotizacion_id "
        "LEFT JOIN pedidos p ON p.id=n.pedido_id "
        "WHERE n.cliente_id=? ORDER BY n.creada DESC, n.id DESC LIMIT ?",
        (cliente_id, limite)).fetchall()]


def no_leidas(conn, cliente_id):
    return conn.execute("SELECT COUNT(*) n FROM notificaciones WHERE cliente_id=? AND leida=0",
                        (cliente_id,)).fetchone()["n"]


def marcar_todas_leidas(conn, cliente_id):
    conn.execute("UPDATE notificaciones SET leida=1 WHERE cliente_id=? AND leida=0", (cliente_id,))


def marcar_leida(conn, cliente_id, notificacion_id):
    fila = conn.execute("SELECT id, tipo, pedido_id, cotizacion_id FROM notificaciones WHERE id=? AND cliente_id=?",
                        (notificacion_id, cliente_id)).fetchone()
    if not fila:
        return None
    conn.execute("UPDATE notificaciones SET leida=1 WHERE id=? AND cliente_id=?", (notificacion_id, cliente_id))
    return dict(fila)


def crear(conn, cliente_id, tipo, titulo, mensaje, creada, cotizacion_id=None, pedido_id=None):
    conn.execute("INSERT INTO notificaciones(cliente_id,tipo,titulo,mensaje,cotizacion_id,pedido_id,creada) "
                 "VALUES (?,?,?,?,?,?,?)",
                 (cliente_id, tipo, titulo[:120], mensaje[:500], cotizacion_id, pedido_id, creada))
