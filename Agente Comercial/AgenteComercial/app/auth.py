"""Registro y autenticación. Sin dependencias de Flask: se puede probar sola.

Reglas:
  * Solo se pueden registrar por la web cuentas de CLIENTE. El rol no viene del formulario.
    Las cuentas de trabajador las crea únicamente el seed.
  * El mensaje de error de login es el mismo si el correo no existe, la clave es incorrecta
    o la cuenta está inactiva (no se revela qué correos existen).
  * Tras 5 fallos seguidos para un correo, se bloquea 5 minutos (protege contra fuerza bruta).
"""
import re
import secrets
import sqlite3
import time
from datetime import datetime

from .bitacora import registrar
from .db import CORREO_CLIENTE_SQL, transaccion
from .seguridad import EMAIL_RE, hashear, verificar

_HASH_FALSO = hashear("clave-inexistente")   # para igualar el tiempo cuando el correo no existe


class LimitadorIntentos:
    def __init__(self, maximo=5, ventana=300, reloj=time.monotonic):
        self.maximo, self.ventana, self.reloj = maximo, ventana, reloj
        self._fallos = {}   # clave -> (cantidad, instante_del_primer_fallo)

    def bloqueado(self, clave):
        c = self._fallos.get(clave)
        if not c:
            return False
        if self.reloj() - c[1] > self.ventana:
            del self._fallos[clave]
            return False
        return c[0] >= self.maximo

    def fallo(self, clave):
        c = self._fallos.get(clave)
        if not c or self.reloj() - c[1] > self.ventana:
            self._fallos[clave] = (1, self.reloj())
        else:
            self._fallos[clave] = (c[0] + 1, c[1])

    def exito(self, clave):
        self._fallos.pop(clave, None)


def _texto(valor, minimo, maximo):
    v = valor.strip() if isinstance(valor, str) else ""
    return v if minimo <= len(v) <= maximo else None


def correo_acceso_en_uso(conn, correo, usuario_id=None):
    return conn.execute("""
        SELECT 1 FROM usuarios u LEFT JOIN clientes c ON c.usuario_id=u.id
        WHERE u.id<>COALESCE(?,0) AND
            (u.email=? OR (u.activo=1 AND c.sintetico=1 AND c.correo_contacto=?))
        LIMIT 1
    """, (usuario_id, correo, correo)).fetchone() is not None


def guardar_correo_cliente(conn, ficha, correo):
    """Guarda el único correo de la ficha dentro de la transacción del llamador."""
    if ficha["activo"] and not ficha["sintetico"]:
        conn.execute("UPDATE usuarios SET email=? WHERE id=?", (correo, ficha["usuario_id"]))
        conn.execute("UPDATE clientes SET correo_contacto='' WHERE id=?", (ficha["id"],))
    else:
        guardado = "" if ficha["activo"] and correo == ficha["correo_base"] else correo
        conn.execute("UPDATE clientes SET correo_contacto=? WHERE id=?", (guardado, ficha["id"]))


def validar_registro(datos):
    """Devuelve (limpio, errores). Solo se leen los campos de la lista blanca."""
    errores, limpio = {}, {}
    email = (datos.get("email") or "").strip().lower() if isinstance(datos.get("email"), str) else ""
    if not EMAIL_RE.match(email) or len(email) > 120:
        errores["email"] = "Ingresa un correo válido."
    limpio["email"] = email

    pw, pw2 = datos.get("password"), datos.get("password2")
    if not isinstance(pw, str) or not (8 <= len(pw) <= 128):
        errores["password"] = "La contraseña debe tener entre 8 y 128 caracteres."
    elif pw != pw2:
        errores["password2"] = "Las contraseñas no coinciden."
    limpio["password"] = pw if isinstance(pw, str) else ""

    for campo, mn, mx, msg in (("empresa", 2, 120, "Indica el nombre de la empresa."),
                               ("direccion", 5, 200, "Indica una dirección (mínimo 5 caracteres)."),
                               ("representante", 2, 100, "Indica el nombre del representante.")):
        v = _texto(datos.get(campo), mn, mx)
        if v is None:
            errores[campo] = msg
        limpio[campo] = v or ""

    ruc = datos.get("ruc").strip() if isinstance(datos.get("ruc"), str) else ""
    if not (ruc.isdigit() and len(ruc) == 11):
        errores["ruc"] = "El RUC debe tener 11 dígitos."
    limpio["ruc"] = ruc

    tel = datos.get("telefono") if isinstance(datos.get("telefono"), str) else ""
    digitos = re.sub(r"[\s\-()+]", "", tel)
    if not (digitos.isdigit() and 7 <= len(digitos) <= 15):
        errores["telefono"] = "Ingresa un teléfono válido (7 a 15 dígitos)."
    limpio["telefono"] = tel.strip()[:20]
    return limpio, errores


def registrar_cliente(conn, datos, ahora=None):
    """Crea usuario (rol cliente) + datos de la empresa. Nunca crea trabajadores."""
    ahora = ahora or datetime.now().replace(microsecond=0)
    limpio, errores = validar_registro(datos)
    if errores:
        return {"ok": False, "errores": errores}
    try:
        with transaccion(conn):
            if correo_acceso_en_uso(conn, limpio["email"]):
                raise sqlite3.IntegrityError("email duplicado")
            if conn.execute("SELECT 1 FROM clientes WHERE ruc=? AND es_visitante=0 LIMIT 1",
                            (limpio["ruc"],)).fetchone():
                return {"ok": False, "errores": {"ruc": "Ese RUC ya tiene una ficha. Contacta a SEGCAL para revisar el registro; no se creará una cuenta duplicada."}}
            uid = conn.execute("INSERT INTO usuarios(email,password_hash,rol,creado) VALUES (?,?, 'cliente', ?)",
                               (limpio["email"], hashear(limpio["password"]), ahora.isoformat(timespec="seconds"))).lastrowid
            cid = conn.execute(
                "INSERT INTO clientes(usuario_id,empresa,ruc,direccion,telefono,representante,sintetico) VALUES (?,?,?,?,?,?,0)",
                (uid, limpio["empresa"], limpio["ruc"], limpio["direccion"], limpio["telefono"], limpio["representante"])).lastrowid
            registrar(conn, f"cliente:{cid}", "REGISTRO_CLIENTE", f"usuario:{uid}", "OK", {}, ahora)
    except sqlite3.IntegrityError:
        return {"ok": False, "errores": {"email": "Ese correo ya está registrado."}}
    return {"ok": True, "usuario_id": uid, "cliente_id": cid}


def crear_cliente_visitante(conn, ahora=None):
    """Crea una identidad comercial sin acceso de cuenta para una conversación anónima."""
    ahora = ahora or datetime.now().replace(microsecond=0)
    email_interno = f"visitante-{secrets.token_hex(16)}@visitor.invalid"
    password_interno = hashear(secrets.token_urlsafe(40))
    with transaccion(conn):
        uid = conn.execute(
            "INSERT INTO usuarios(email,password_hash,rol,activo,creado) VALUES (?,?, 'cliente',0,?)",
            (email_interno, password_interno, ahora.isoformat(timespec="seconds")),
        ).lastrowid
        cid = conn.execute(
            "INSERT INTO clientes(usuario_id,empresa,ruc,direccion,telefono,representante,es_visitante) "
            "VALUES (?,?,?,?,?,?,1)",
            (uid, "Visitante pendiente", "00000000000", "Pendiente", "0000000", "Visitante"),
        ).lastrowid
        registrar(conn, "anonimo", "INICIAR_CHAT_VISITANTE", f"cliente:{cid}", "OK", {}, ahora)
    return cid


def guardar_datos_visitante(conn, cliente_id, datos, ahora=None):
    """Guarda los datos de contacto del visitante solo tras su consentimiento explícito."""
    ahora = ahora or datetime.now().replace(microsecond=0)
    limpio, errores = {}, {}
    for campo, minimo, maximo, mensaje in (
        ("empresa", 2, 120, "Indica el nombre de la empresa."),
        ("direccion", 5, 200, "Indica una dirección válida."),
        ("representante", 2, 100, "Indica el nombre del representante."),
    ):
        valor = _texto(datos.get(campo), minimo, maximo)
        if valor is None:
            errores[campo] = mensaje
        limpio[campo] = valor or ""

    ruc = datos.get("ruc", "")
    ruc = ruc.strip() if isinstance(ruc, str) else ""
    if not (ruc.isdigit() and len(ruc) == 11):
        errores["ruc"] = "El RUC debe tener 11 dígitos."
    limpio["ruc"] = ruc

    telefono = datos.get("telefono", "")
    telefono = telefono.strip() if isinstance(telefono, str) else ""
    digitos = re.sub(r"[\s\-()+]", "", telefono)
    if not (digitos.isdigit() and 7 <= len(digitos) <= 15):
        errores["telefono"] = "Indica un teléfono válido (7 a 15 dígitos)."
    limpio["telefono"] = telefono[:20]

    correo = datos.get("correo", "")
    correo = correo.strip().lower() if isinstance(correo, str) else ""
    if not EMAIL_RE.match(correo) or len(correo) > 120:
        errores["correo"] = "Indica un correo válido."
    limpio["correo"] = correo
    if errores:
        return {"ok": False, "errores": errores}

    with transaccion(conn):
        fila = conn.execute("SELECT id, es_visitante FROM clientes WHERE id=?", (cliente_id,)).fetchone()
        if not fila or not fila["es_visitante"]:
            return {"ok": False, "motivo": "NO_AUTORIZADO"}
        conn.execute(
            "UPDATE clientes SET empresa=?,ruc=?,direccion=?,telefono=?,representante=?,correo_contacto=?,"
            "acepta_contacto=1,consentimiento_en=? WHERE id=?",
            (limpio["empresa"], limpio["ruc"], limpio["direccion"], limpio["telefono"],
             limpio["representante"], limpio["correo"], ahora.isoformat(timespec="seconds"), cliente_id),
        )
        registrar(conn, f"bot:cliente:{cliente_id}", "DATOS_VISITANTE", f"cliente:{cliente_id}", "CONSENTIDO",
                  {"campos": ["empresa", "ruc", "direccion", "telefono", "representante", "correo"]}, ahora)
    return {"ok": True, "cliente_id": cliente_id}


def actualizar_perfil_cliente(conn, usuario_id, datos, ahora=None):
    """Actualiza la ficha del cliente autenticado y su correo de acceso."""
    ahora = ahora or datetime.now().replace(microsecond=0)
    limpio, errores = {}, {}
    for campo, mn, mx, msg in (("empresa", 2, 120, "Indica el nombre de la empresa."),
                               ("direccion", 5, 200, "Indica una dirección (mínimo 5 caracteres)."),
                               ("representante", 2, 100, "Indica el nombre del representante.")):
        valor = _texto(datos.get(campo), mn, mx)
        if valor is None:
            errores[campo] = msg
        limpio[campo] = valor or ""

    ruc = datos.get("ruc").strip() if isinstance(datos.get("ruc"), str) else ""
    if not (ruc.isdigit() and len(ruc) == 11):
        errores["ruc"] = "El RUC debe tener 11 dígitos."
    limpio["ruc"] = ruc

    tel = datos.get("telefono") if isinstance(datos.get("telefono"), str) else ""
    digitos = re.sub(r"[\s\-()+]", "", tel)
    if not (digitos.isdigit() and 7 <= len(digitos) <= 15):
        errores["telefono"] = "Ingresa un teléfono válido (7 a 15 dígitos)."
    limpio["telefono"] = tel.strip()[:20]
    correo = None
    if "email" in datos:
        correo = _texto(datos.get("email"), 1, 120)
        if not correo or not EMAIL_RE.fullmatch(correo):
            errores["email"] = "Ingresa un correo válido."
        else:
            correo = correo.lower()
    if errores:
        return {"ok": False, "errores": errores}

    with transaccion(conn):
        fila = conn.execute(
            "SELECT c.id,c.usuario_id,c.sintetico,u.activo,u.email AS correo_base "
            "FROM usuarios u JOIN clientes c ON c.usuario_id=u.id "
            "WHERE u.id=? AND u.rol='cliente' AND u.activo=1", (usuario_id,)
        ).fetchone()
        if not fila:
            return {"ok": False, "motivo": "NO_AUTORIZADO"}
        if conn.execute("SELECT 1 FROM clientes WHERE ruc=? AND id<>? LIMIT 1",
                        (limpio["ruc"], fila["id"])).fetchone():
            return {"ok": False, "errores": {"ruc": "Ese RUC ya pertenece a otro contacto."}}
        if correo and correo_acceso_en_uso(conn, correo, usuario_id):
            return {"ok": False, "errores": {"email": "Ese correo ya está registrado en otra cuenta."}}
        conn.execute(
            "UPDATE clientes SET empresa=?, ruc=?, direccion=?, telefono=?, representante=? WHERE id=?",
            (limpio["empresa"], limpio["ruc"], limpio["direccion"], limpio["telefono"],
             limpio["representante"], fila["id"])
        )
        campos = ["empresa", "ruc", "direccion", "telefono", "representante"]
        if correo is not None:
            guardar_correo_cliente(conn, fila, correo)
            campos.append("correo")
        registrar(conn, f"cliente:{fila['id']}", "ACTUALIZAR_PERFIL_CLIENTE", f"cliente:{fila['id']}",
                  "OK", {"campos": campos}, ahora)
    return {"ok": True, "cliente_id": fila["id"]}


def autenticar(conn, email, password, limitador, ahora=None):
    """Devuelve {"ok": True, "usuario": {...}} o {"ok": False, "motivo": "CREDENCIALES"|"BLOQUEADO"}."""
    ahora = ahora or datetime.now().replace(microsecond=0)
    email = email.strip().lower()[:120] if isinstance(email, str) else ""
    password = password if isinstance(password, str) else ""
    if limitador.bloqueado(email):
        with transaccion(conn):
            registrar(conn, "anonimo", "LOGIN", f"email:{email}", "BLOQUEADO", {}, ahora)
        return {"ok": False, "motivo": "BLOQUEADO"}
    u = conn.execute(f"SELECT u.id, {CORREO_CLIENTE_SQL} AS email, u.rol, u.activo, u.password_hash,"
                     f" c.id AS cliente_id FROM usuarios u LEFT JOIN clientes c ON c.usuario_id=u.id"
                     f" WHERE u.activo=1 AND ({CORREO_CLIENTE_SQL})=?", (email,)).fetchone()
    valido = verificar(password, u["password_hash"] if u else _HASH_FALSO)
    if not (u and valido and u["activo"] == 1):
        limitador.fallo(email)
        with transaccion(conn):
            registrar(conn, "anonimo", "LOGIN", f"email:{email}", "FALLIDO", {}, ahora)
        return {"ok": False, "motivo": "CREDENCIALES"}
    limitador.exito(email)
    with transaccion(conn):
        registrar(conn, f"{u['rol']}:{u['cliente_id'] or u['id']}", "LOGIN", f"usuario:{u['id']}", "OK", {}, ahora)
    return {"ok": True, "usuario": {"id": u["id"], "email": u["email"], "rol": u["rol"], "cliente_id": u["cliente_id"]}}
