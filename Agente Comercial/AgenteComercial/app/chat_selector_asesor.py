"""Conversación interna para identificar el cliente que atenderá el asesor."""
import json
import re
import unicodedata
from datetime import datetime

from . import motor_reglas as mr, consultas_chat, panel

MAX_HISTORIAL = 40


def _norm(texto):
    texto = unicodedata.normalize("NFD", (texto or "").lower())
    return "".join(c for c in texto if unicodedata.category(c) != "Mn")


def _decir(conn, asesor_id, rol, texto, ahora):
    conn.execute("INSERT INTO mensajes_chat_asesor_selector(asesor_id,rol,texto,fecha) VALUES (?,?,?,?)",
                 (asesor_id, rol, texto[:2500], ahora.isoformat(timespec="seconds")))


def iniciar(conn, asesor_id, ahora=None):
    ahora = ahora or datetime.now().replace(microsecond=0)
    if conn.execute("SELECT 1 FROM mensajes_chat_asesor_selector WHERE asesor_id=? LIMIT 1", (asesor_id,)).fetchone():
        return
    clientes = panel.listar_contactos(conn)[:8]
    datos = {"candidatos": [c["id"] for c in clientes]}
    conn.execute("INSERT INTO asesor_chat_selector_estado(asesor_id,estado,datos) VALUES (?,'BUSCAR_CLIENTE',?)",
                 (asesor_id, json.dumps(datos, ensure_ascii=False)))
    _decir(conn, asesor_id, "bot",
           "Soy el copiloto interno del equipo comercial SEGCAL. ¿A qué cliente atendemos? "
           "Escribe su empresa, representante o correo, o elige una opción para revisar su atención.", ahora)
    if not clientes:
        _decir(conn, asesor_id, "bot", "Todavía no hay clientes registrados.", ahora)


def _estado(conn, asesor_id):
    fila = conn.execute("SELECT estado,datos FROM asesor_chat_selector_estado WHERE asesor_id=?", (asesor_id,)).fetchone()
    if not fila:
        return "BUSCAR_CLIENTE", {}
    try:
        datos = json.loads(fila["datos"] or "{}")
    except ValueError:
        datos = {}
    return fila["estado"], datos


def _guardar(conn, asesor_id, estado, datos):
    conn.execute("INSERT INTO asesor_chat_selector_estado(asesor_id,estado,datos) VALUES (?,?,?) "
                 "ON CONFLICT(asesor_id) DO UPDATE SET estado=excluded.estado,datos=excluded.datos",
                 (asesor_id, estado, json.dumps(datos, ensure_ascii=False)))


def historial(conn, asesor_id):
    filas = conn.execute("SELECT rol,texto,fecha FROM mensajes_chat_asesor_selector WHERE asesor_id=? "
                         "ORDER BY id DESC LIMIT ?", (asesor_id, MAX_HISTORIAL)).fetchall()
    return [dict(f) for f in reversed(filas)]


def opciones(conn, asesor_id):
    estado, datos = _estado(conn, asesor_id)
    botones = []
    if estado == "CLIENTE_SELECCIONADO" and datos.get("cliente_id"):
        botones = [("abrir_cliente", "Abrir chat de este cliente"), ("buscar_otro", "Elegir otro cliente")]
    else:
        ids = datos.get("candidatos", [])
        for cliente_id in ids[:8]:
            c = panel.obtener_contacto(conn, cliente_id)
            if c:
                botones.append((f"cliente:{cliente_id}", c["empresa"][:90]))
    return {"estado": estado, "botones": botones,
            "texto": "Escribe empresa, representante o correo para encontrar al cliente…"}


def _seleccionar(conn, asesor_id, cliente_id, ahora):
    cliente = panel.obtener_contacto(conn, cliente_id)
    if not cliente:
        return "No encontré ese cliente en el directorio.", "BUSCAR_CLIENTE", {"candidatos": []}, None
    cots = mr.listar_cotizaciones(conn, cliente_id)
    vigentes = [c for c in cots if c["estado"] == "VIGENTE"]
    if cots:
        lineas = "\n".join(f"• {c['codigo']} · {c['estado'].lower()} · {c['total']:.2f} sin IGV" for c in cots[:6])
        detalle = f"Tiene {len(cots)} cotización(es); {len(vigentes)} siguen vigentes:\n{lineas}"
    else:
        detalle = "Todavía no tiene cotizaciones registradas."
    datos = {"cliente_id": cliente_id}
    texto = f"Seleccioné a {cliente['empresa']}. {detalle}\n\nAbre su conversación para elegir una cotización y preparar cambios."
    _guardar(conn, asesor_id, "CLIENTE_SELECCIONADO", datos)
    _decir(conn, asesor_id, "bot", texto, ahora)
    return texto, "CLIENTE_SELECCIONADO", datos, None


def _extraer_busqueda(texto):
    n = _norm(texto).strip(" .,!?:;")
    patrones = (r"(?:cotizaciones?|pedidos?)\s+(?:de|del|para)\s+(.+)$",
                r"\bcliente\s+(?:de\s+)?(.+)$", r"\b(?:para|empresa)\s+(.+)$")
    for patron in patrones:
        m = re.search(patron, n)
        if m:
            return m.group(1).strip(" .,!?:;")
    n = re.sub(r"^(?:quiero\s+)?(?:ver|revisar|mostrar|buscar|atender)\s+", "", n)
    n = re.sub(r"^(?:las?\s+)?(?:cotizaciones?|pedidos?)\s+", "", n)
    return n.strip(" .,!?:;")


def _buscar(conn, termino):
    if len(termino) < 2:
        return []
    palabras = [p for p in termino.split() if len(p) > 1 and p not in {"de", "del", "la", "el", "los", "las", "empresa", "cliente"}]
    if not palabras:
        return []
    clientes = panel.listar_contactos(conn)
    resultados = []
    for c in clientes:
        campos = _norm(" ".join((c.get("empresa", ""), c.get("representante", ""), c.get("email", ""))))
        if termino in campos or all(p in campos for p in palabras):
            resultados.append(c)
    return resultados[:8]


def procesar(conn, asesor_id, texto=None, accion=None, ahora=None, orientador=None):
    ahora = ahora or datetime.now().replace(microsecond=0)
    iniciar(conn, asesor_id, ahora)
    estado, datos = _estado(conn, asesor_id)
    if accion:
        accion = accion.strip()[:80]
        _decir(conn, asesor_id, "asesor", "Elegir cliente" if accion.startswith("cliente:") else accion.replace("_", " "), ahora)
        nombre, _, arg = accion.partition(":")
        if nombre == "buscar_otro":
            clientes = panel.listar_contactos(conn)[:8]
            datos = {"candidatos": [c["id"] for c in clientes]}
            _guardar(conn, asesor_id, "BUSCAR_CLIENTE", datos)
            respuesta = "Copiloto interno listo. ¿A qué cliente atendemos ahora? Escribe su empresa o elige de la lista."
            _decir(conn, asesor_id, "bot", respuesta, ahora)
        elif nombre == "cliente" and estado != "CLIENTE_SELECCIONADO":
            try:
                cliente_id = int(arg)
            except ValueError:
                cliente_id = None
            if cliente_id not in datos.get("candidatos", []):
                respuesta = "Elige un cliente de las opciones actuales o búscalo por nombre."
                _decir(conn, asesor_id, "bot", respuesta, ahora)
            else:
                _seleccionar(conn, asesor_id, cliente_id, ahora)
        elif nombre == "abrir_cliente" and estado == "CLIENTE_SELECCIONADO":
            cliente_id = datos.get("cliente_id")
            if not panel.obtener_contacto(conn, cliente_id):
                _guardar(conn, asesor_id, "BUSCAR_CLIENTE", {"candidatos": []})
                respuesta = "Ese cliente ya no está en el directorio. Busca otro."
                _decir(conn, asesor_id, "bot", respuesta, ahora)
                cliente_id = None
            else:
                return {"abrir_cliente_id": cliente_id}
        else:
            respuesta = "Primero busca y selecciona un cliente del directorio."
            _decir(conn, asesor_id, "bot", respuesta, ahora)
    else:
        texto = " ".join((texto or "").split())[:300]
        if not texto:
            return {}
        _decir(conn, asesor_id, "asesor", texto, ahora)
        consulta = consultas_chat.responder(conn, texto, rol="asesor", cliente_id=datos.get("cliente_id"))
        if consulta is not None:
            _decir(conn, asesor_id, "bot", consulta, ahora)
            return {}
        if estado == "CLIENTE_SELECCIONADO":
            if re.search(r"\b(otro|cambiar|buscar|seleccionar)\b", _norm(texto)):
                clientes = panel.listar_contactos(conn)[:8]
                datos = {"candidatos": [c["id"] for c in clientes]}
                _guardar(conn, asesor_id, "BUSCAR_CLIENTE", datos)
                respuesta = "De acuerdo. Escribe el nombre de la empresa o elige otro cliente de la lista."
            else:
                cliente = panel.obtener_contacto(conn, datos.get("cliente_id"))
                respuesta = (orientador(texto, "asesor") if orientador and consultas_chat.es_pregunta(texto)
                             else f"Ya seleccioné a {cliente['empresa']}. Abre su conversación o elige otro cliente.")
            _decir(conn, asesor_id, "bot", respuesta, ahora)
        else:
            termino = _extraer_busqueda(texto)
            resultados = _buscar(conn, termino)
            if len(resultados) == 1:
                _seleccionar(conn, asesor_id, resultados[0]["id"], ahora)
            elif resultados:
                datos = {"candidatos": [c["id"] for c in resultados]}
                _guardar(conn, asesor_id, "ELEGIR_CLIENTE", datos)
                nombres = "\n".join(f"• {c['empresa']}" for c in resultados)
                _decir(conn, asesor_id, "bot", "Encontré varias cuentas. Elige el cliente correcto:\n" + nombres, ahora)
            elif orientador and consultas_chat.es_pregunta(texto):
                _decir(conn, asesor_id, "bot", orientador(texto, "asesor"), ahora)
            else:
                clientes = panel.listar_contactos(conn)[:8]
                datos = {"candidatos": [c["id"] for c in clientes]}
                _guardar(conn, asesor_id, "BUSCAR_CLIENTE", datos)
                _decir(conn, asesor_id, "bot", "No pude vincular tu mensaje a una cuenta. Indica la empresa o el "
                       "correo, o abre Gestión manual. Para consultar una decisión, indica el folio ESC o COT.", ahora)
    return {}


def reiniciar(conn, asesor_id, ahora=None):
    ahora = ahora or datetime.now().replace(microsecond=0)
    conn.execute("DELETE FROM mensajes_chat_asesor_selector WHERE asesor_id=?", (asesor_id,))
    conn.execute("DELETE FROM asesor_chat_selector_estado WHERE asesor_id=?", (asesor_id,))
    iniciar(conn, asesor_id, ahora)
