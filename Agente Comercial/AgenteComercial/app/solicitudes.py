"""Solicitudes públicas de cotización. El visitante registra una solicitud, no una cotización ni un pedido."""
import json
import re
import secrets
from datetime import datetime

from .bitacora import registrar
from .db import transaccion

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _texto(valor, minimo, maximo):
    valor = valor.strip() if isinstance(valor, str) else ""
    return valor if minimo <= len(valor) <= maximo else None


def crear(conn, datos, producto_ids, cantidades, ahora=None):
    """Valida datos de contacto e ítems del catálogo y guarda una solicitud pendiente."""
    ahora = ahora or datetime.now().replace(microsecond=0)
    limpio, errores = {}, {}
    for campo, mn, mx, mensaje in (
        ("empresa", 2, 120, "Indica el nombre de la empresa."),
        ("direccion", 5, 200, "Indica una dirección (mínimo 5 caracteres)."),
        ("representante", 2, 100, "Indica el nombre del representante."),
    ):
        valor = _texto(datos.get(campo), mn, mx)
        if valor is None:
            errores[campo] = mensaje
        limpio[campo] = valor or ""

    ruc = datos.get("ruc").strip() if isinstance(datos.get("ruc"), str) else ""
    if not (ruc.isdigit() and len(ruc) == 11):
        errores["ruc"] = "El RUC debe tener 11 dígitos."
    limpio["ruc"] = ruc

    telefono = datos.get("telefono") if isinstance(datos.get("telefono"), str) else ""
    digitos = re.sub(r"[\s\-()+]", "", telefono)
    if not (digitos.isdigit() and 7 <= len(digitos) <= 15):
        errores["telefono"] = "Ingresa un teléfono válido (7 a 15 dígitos)."
    limpio["telefono"] = telefono.strip()[:20]

    correo = datos.get("correo").strip().lower() if isinstance(datos.get("correo"), str) else ""
    if not _EMAIL.match(correo) or len(correo) > 120:
        errores["correo"] = "Ingresa un correo válido."
    limpio["correo"] = correo
    if datos.get("acepta_contacto") not in ("on", "1", "true"):
        errores["acepta_contacto"] = "Confirma que el equipo puede usar estos datos para responder a esta solicitud."

    producto_ids = producto_ids if isinstance(producto_ids, list) else []
    cantidades = cantidades if isinstance(cantidades, list) else []
    if len(producto_ids) != len(cantidades):
        errores["productos"] = "Revisa los productos y sus cantidades."
    elif not producto_ids or len(producto_ids) > 8:
        errores["productos"] = "Agrega entre 1 y 8 productos."

    items_por_id = {}
    if "productos" not in errores:
        for producto_id, cantidad in zip(producto_ids, cantidades):
            if not str(producto_id).strip() and not str(cantidad).strip():
                continue
            if not str(producto_id).strip() or not str(cantidad).strip():
                errores["productos"] = "Completa producto y cantidad en cada fila que uses."
                break
            try:
                pid = int(producto_id)
                qty = int(cantidad)
            except (TypeError, ValueError):
                errores["productos"] = "Selecciona productos y cantidades válidas."
                break
            if pid <= 0 or qty <= 0 or qty > 1_000_000:
                errores["productos"] = "Selecciona productos y cantidades válidas."
                break
            fila = conn.execute(
                "SELECT id, sku, descripcion, categoria, talla, unidad FROM productos WHERE id=? AND activo=1",
                (pid,),
            ).fetchone()
            if not fila:
                errores["productos"] = "Uno de los productos ya no está disponible en el catálogo."
                break
            item = items_por_id.setdefault(pid, {
                "sku": fila["sku"], "descripcion": fila["descripcion"], "categoria": fila["categoria"],
                "talla": fila["talla"], "unidad": fila["unidad"], "cantidad": 0,
            })
            item["cantidad"] += qty
            if item["cantidad"] > 1_000_000:
                errores["productos"] = "La cantidad total por producto supera el límite del formulario."
                break
    if not items_por_id and "productos" not in errores:
        errores["productos"] = "Agrega al menos un producto."
    if errores:
        return {"ok": False, "errores": errores}

    folio = f"WEB-{ahora:%y%m%d}-{secrets.token_hex(3).upper()}"
    with transaccion(conn):
        sid = conn.execute(
            "INSERT INTO solicitudes_visitante(folio,empresa,ruc,direccion,telefono,representante,correo,items,"
            "acepta_contacto,creado) VALUES (?,?,?,?,?,?,?,?,1,?)",
            (folio, limpio["empresa"], limpio["ruc"], limpio["direccion"], limpio["telefono"],
             limpio["representante"], limpio["correo"], json.dumps(list(items_por_id.values()), ensure_ascii=False),
             ahora.isoformat(timespec="seconds")),
        ).lastrowid
        registrar(conn, "anonimo", "SOLICITUD_VISITANTE", f"solicitud:{folio}", "OK",
                  {"lineas": len(items_por_id)}, ahora)
    return {"ok": True, "id": sid, "folio": folio}


def nuevas(conn):
    return conn.execute("SELECT COUNT(*) AS n FROM solicitudes_visitante WHERE estado='NUEVA'").fetchone()["n"]


def listar(conn, estado=None):
    sql = "SELECT id, folio, empresa, representante, correo, telefono, estado, creado FROM solicitudes_visitante"
    args = []
    if estado in ("NUEVA", "ATENDIDA"):
        sql += " WHERE estado=?"
        args.append(estado)
    sql += " ORDER BY CASE estado WHEN 'NUEVA' THEN 0 ELSE 1 END, creado DESC, id DESC"
    return [dict(f) for f in conn.execute(sql, args).fetchall()]


def obtener(conn, solicitud_id):
    fila = conn.execute("SELECT * FROM solicitudes_visitante WHERE id=?", (solicitud_id,)).fetchone()
    if not fila:
        return None
    resultado = dict(fila)
    try:
        resultado["items"] = json.loads(resultado["items"])
    except (TypeError, ValueError):
        resultado["items"] = []
    return resultado


def marcar_atendida(conn, solicitud_id, trabajador_id, ahora=None):
    ahora = ahora or datetime.now().replace(microsecond=0)
    with transaccion(conn):
        rol = conn.execute("SELECT rol, activo FROM usuarios WHERE id=?", (trabajador_id,)).fetchone()
        solicitud = conn.execute(
            "SELECT folio, estado FROM solicitudes_visitante WHERE id=?", (solicitud_id,)
        ).fetchone()
        if not (rol and rol["rol"] == "supervisor" and rol["activo"] == 1):
            return {"ok": False, "motivo": "NO_AUTORIZADO"}
        if not solicitud:
            return {"ok": False, "motivo": "NO_ENCONTRADA"}
        if solicitud["estado"] == "ATENDIDA":
            return {"ok": False, "motivo": "YA_ATENDIDA"}
        conn.execute(
            "UPDATE solicitudes_visitante SET estado='ATENDIDA', atendido_en=?, atendido_por=? WHERE id=?",
            (ahora.isoformat(timespec="seconds"), trabajador_id, solicitud_id),
        )
        registrar(conn, f"supervisor:{trabajador_id}", "ATENDER_SOLICITUD_VISITANTE",
                  f"solicitud:{solicitud['folio']}", "OK", {}, ahora)
    return {"ok": True}
