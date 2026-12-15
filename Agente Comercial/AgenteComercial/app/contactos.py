"""Gestión controlada de contactos comerciales para los roles internos."""
import re
import secrets
from datetime import datetime

from .auth import correo_acceso_en_uso, guardar_correo_cliente
from .bitacora import registrar
from .db import transaccion
from .seguridad import EMAIL_RE, hashear


def _texto(datos, campo, minimo, maximo, mensaje, errores):
    valor = datos.get(campo)
    valor = valor.strip() if isinstance(valor, str) else ""
    if not minimo <= len(valor) <= maximo:
        errores[campo] = mensaje
    return valor[:maximo]


def _validar_operativos(datos):
    errores = {}
    limpio = {
        "direccion": _texto(datos, "direccion", 5, 200, "Indica una dirección válida.", errores),
        "representante": _texto(datos, "representante", 2, 100, "Indica el nombre del representante.", errores),
    }
    telefono = datos.get("telefono")
    telefono = telefono.strip() if isinstance(telefono, str) else ""
    digitos = re.sub(r"[\s\-()+]", "", telefono)
    if not digitos.isdigit() or not 7 <= len(digitos) <= 15:
        errores["telefono"] = "Ingresa un teléfono válido (7 a 15 dígitos)."
    limpio["telefono"] = telefono[:20]

    correo = datos.get("correo")
    correo = correo.strip().lower() if isinstance(correo, str) else ""
    if correo and (not EMAIL_RE.fullmatch(correo) or len(correo) > 120):
        errores["correo"] = "Ingresa un correo válido o deja el campo vacío."
    limpio["correo"] = correo[:120]
    return limpio, errores


def _ruc_en_uso(conn, ruc, excluir_id=None):
    sql = "SELECT 1 FROM clientes WHERE ruc=? AND es_visitante=0"
    params = [ruc]
    if excluir_id is not None:
        sql += " AND id<>?"
        params.append(excluir_id)
    return conn.execute(sql + " LIMIT 1", params).fetchone() is not None


def crear(conn, datos, actor, rol, ahora=None):
    """Crea una ficha de contacto sin emitir credenciales de acceso al portal."""
    if rol not in ("asesor", "supervisor"):
        return {"ok": False, "motivo": "NO_AUTORIZADO"}
    ahora = ahora or datetime.now().replace(microsecond=0)
    errores = {}
    empresa = _texto(datos, "empresa", 2, 120, "Indica la razón social o nombre de la empresa.", errores)
    direccion = _texto(datos, "direccion", 5, 200, "Indica una dirección válida.", errores)
    representante = _texto(datos, "representante", 2, 100, "Indica el nombre del representante.", errores)
    ruc = datos.get("ruc")
    ruc = ruc.strip() if isinstance(ruc, str) else ""
    if not (ruc.isdigit() and len(ruc) == 11):
        errores["ruc"] = "El RUC debe tener 11 dígitos."
    telefono = datos.get("telefono")
    telefono = telefono.strip() if isinstance(telefono, str) else ""
    digitos = re.sub(r"[\s\-()+]", "", telefono)
    if not digitos.isdigit() or not 7 <= len(digitos) <= 15:
        errores["telefono"] = "Ingresa un teléfono válido (7 a 15 dígitos)."
    correo = datos.get("correo")
    correo = correo.strip().lower() if isinstance(correo, str) else ""
    if correo and (not EMAIL_RE.fullmatch(correo) or len(correo) > 120):
        errores["correo"] = "Ingresa un correo válido o deja el campo vacío."
    if errores:
        return {"ok": False, "errores": errores}

    with transaccion(conn):
        if _ruc_en_uso(conn, ruc):
            return {"ok": False, "errores": {"ruc": "Ya existe un contacto con ese RUC."}}
        email_interno = f"contacto-{secrets.token_hex(20)}@contact.invalid"
        clave_interna = hashear(secrets.token_urlsafe(40))
        uid = conn.execute(
            "INSERT INTO usuarios(email,password_hash,rol,activo,creado) VALUES (?,?, 'cliente',0,?)",
            (email_interno, clave_interna, ahora.isoformat(timespec="seconds")),
        ).lastrowid
        cid = conn.execute(
            "INSERT INTO clientes(usuario_id,empresa,ruc,direccion,telefono,representante,correo_contacto,"
            "es_visitante,acepta_contacto,condicion_pago,sintetico,archivado) "
            "VALUES (?,?,?,?,?,?,?,0,0,'contado',0,0)",
            (uid, empresa, ruc, direccion, telefono[:20], representante, correo),
        ).lastrowid
        registrar(conn, actor, "CREAR_CONTACTO", f"cliente:{cid}", "OK",
                  {"campos": ["empresa", "ruc", "direccion", "telefono", "representante", "correo"]}, ahora)
    return {"ok": True, "cliente_id": cid}


def actualizar_operativos(conn, cliente_id, datos, actor, rol, ahora=None):
    if rol not in ("asesor", "supervisor"):
        return {"ok": False, "motivo": "NO_AUTORIZADO"}
    limpio, errores = _validar_operativos(datos)
    if errores:
        return {"ok": False, "errores": errores}
    ahora = ahora or datetime.now().replace(microsecond=0)
    with transaccion(conn):
        fila = conn.execute("SELECT c.id,c.usuario_id,c.sintetico,u.activo,u.email AS correo_base FROM clientes c "
                            "JOIN usuarios u ON u.id=c.usuario_id WHERE c.id=?", (cliente_id,)).fetchone()
        if not fila:
            return {"ok": False, "motivo": "NO_ENCONTRADO"}
        correo = limpio["correo"]
        campos = ["direccion", "telefono", "representante"]
        if "correo" in datos:
            if fila["activo"] and (not correo or correo_acceso_en_uso(conn, correo, fila["usuario_id"])):
                mensaje = ("Ese correo ya está registrado en otra cuenta." if correo
                           else "Ingresa un correo válido para esta cuenta.")
                return {"ok": False, "errores": {"correo": mensaje}}
            guardar_correo_cliente(conn, fila, correo)
            campos.append("correo")
        conn.execute(
            "UPDATE clientes SET direccion=?,telefono=?,representante=? WHERE id=?",
            (limpio["direccion"], limpio["telefono"], limpio["representante"], cliente_id),
        )
        registrar(conn, actor, "ACTUALIZAR_CONTACTO", f"cliente:{cliente_id}", "OK",
                  {"campos": campos}, ahora)
    return {"ok": True, "cliente_id": cliente_id}


def actualizar_legales(conn, cliente_id, datos, actor, rol, ahora=None):
    if rol != "supervisor":
        return {"ok": False, "motivo": "NO_AUTORIZADO"}
    errores = {}
    empresa = _texto(datos, "empresa", 2, 120, "Indica la razón social o nombre de la empresa.", errores)
    ruc = datos.get("ruc")
    ruc = ruc.strip() if isinstance(ruc, str) else ""
    if not (ruc.isdigit() and len(ruc) == 11):
        errores["ruc"] = "El RUC debe tener 11 dígitos."
    if errores:
        return {"ok": False, "errores": errores}
    ahora = ahora or datetime.now().replace(microsecond=0)
    with transaccion(conn):
        fila = conn.execute("SELECT id FROM clientes WHERE id=?", (cliente_id,)).fetchone()
        if not fila:
            return {"ok": False, "motivo": "NO_ENCONTRADO"}
        if _ruc_en_uso(conn, ruc, excluir_id=cliente_id):
            return {"ok": False, "errores": {"ruc": "Ese RUC pertenece a otro contacto."}}
        conn.execute("UPDATE clientes SET empresa=?,ruc=? WHERE id=?", (empresa, ruc, cliente_id))
        registrar(conn, actor, "ACTUALIZAR_DATOS_LEGALES", f"cliente:{cliente_id}", "OK",
                  {"campos": ["empresa", "ruc"]}, ahora)
    return {"ok": True, "cliente_id": cliente_id}


def cambiar_archivado(conn, cliente_id, archivado, actor, rol, ahora=None):
    if rol not in ("asesor", "supervisor"):
        return {"ok": False, "motivo": "NO_AUTORIZADO"}
    ahora = ahora or datetime.now().replace(microsecond=0)
    archivado = int(bool(archivado))
    with transaccion(conn):
        fila = conn.execute("SELECT archivado FROM clientes WHERE id=?", (cliente_id,)).fetchone()
        if not fila:
            return {"ok": False, "motivo": "NO_ENCONTRADO"}
        if fila["archivado"] == archivado:
            return {"ok": True, "cliente_id": cliente_id, "sin_cambios": True}
        conn.execute("UPDATE clientes SET archivado=? WHERE id=?", (archivado, cliente_id))
        registrar(conn, actor, "ARCHIVAR_CONTACTO" if archivado else "REACTIVAR_CONTACTO",
                  f"cliente:{cliente_id}", "OK", {"archivado": bool(archivado)}, ahora)
    return {"ok": True, "cliente_id": cliente_id, "archivado": bool(archivado)}
