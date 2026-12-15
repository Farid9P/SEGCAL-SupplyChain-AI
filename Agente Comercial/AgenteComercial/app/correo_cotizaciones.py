"""Cola persistente y envío SMTP de documentos comerciales."""
import json
import logging
import os
import re
import smtplib
import ssl
from contextlib import closing
from datetime import datetime, timedelta
from email.errors import MessageError
from email.headerregistry import Address
from email.message import EmailMessage
from threading import Thread
from time import sleep

from .bitacora import registrar
from .db import CORREO_CLIENTE_SQL, conectar, transaccion

EVENTOS_PEDIDO = {
    "CONFIRMADO": ("Pedido confirmado", "Confirmamos tu pedido."),
    "PARCIAL": ("Entregas parciales aceptadas", "Registramos tu aceptación de las entregas parciales."),
    "SALDO": ("Pedido completo", "Confirmamos que podemos atender el saldo de tu pedido."),
    "FECHA": ("Fecha estimada actualizada", "Registramos una actualización de la fecha estimada de entrega."),
    "CANCELADO": ("Pedido cancelado", "Registramos la cancelación del pedido."),
}
ESTADOS = {"PENDIENTE": "Pendiente", "ENVIANDO": "En proceso", "ENVIADO": "Aceptado por el servidor de correo",
           "NO_ENVIADO": "Fallido", "SIN_CONFIRMACION": "Sin confirmación de envío",
           "OMITIDO": "Omitido por cambio de correo o contacto"}
_LOGGER = logging.getLogger(__name__)


def _habilitado(entorno):
    return entorno.get("COTIZACIONES_CORREO_HABILITADO", "").strip().lower() in ("1", "true")


def _direccion(valor):
    valor = (valor or "").strip()
    if len(valor) > 254 or not re.fullmatch(r"[^\s<>@]+@[^\s<>@]+\.[^\s<>@]+", valor):
        return ""
    try:
        parte = Address(addr_spec=valor)
    except (TypeError, ValueError, MessageError):
        return ""
    dominio = parte.domain.lower()
    if dominio.endswith((".invalid", ".test", ".example", ".localhost")):
        return ""
    return Address(username=parte.username, domain=dominio).addr_spec


def destinatario(cliente):
    """Permite correos explícitos de prueba y descarta las direcciones del seed."""
    if not cliente or cliente.get("archivado") or (cliente.get("es_visitante") and not cliente.get("acepta_contacto")):
        return ""
    correo = _direccion(cliente.get("email"))
    if cliente.get("sintetico") and correo.rsplit("@", 1)[-1] == "demo.pe":
        return ""
    return correo


class EnviadorSMTP:
    def __init__(self, entorno, testing=False):
        self.host = entorno.get("COTIZACIONES_SMTP_HOST", "").strip()
        self.remitente = _direccion(entorno.get("COTIZACIONES_SMTP_REMITENTE", ""))
        self.usuario = entorno.get("COTIZACIONES_SMTP_USUARIO", "")
        self.clave = entorno.get("COTIZACIONES_SMTP_CLAVE", "")
        self.seguridad = entorno.get("COTIZACIONES_SMTP_SEGURIDAD", "STARTTLS").strip().upper()
        try:
            self.puerto = int(entorno.get("COTIZACIONES_SMTP_PUERTO", "465" if self.seguridad == "SSL" else "587"))
        except ValueError:
            self.puerto = 0
        self.habilitado = bool(
            not testing and _habilitado(entorno) and self.host and self.remitente and 1 <= self.puerto <= 65535
            and self.seguridad in ("STARTTLS", "SSL") and bool(self.usuario) == bool(self.clave)
        )

    def enviar(self, destino, codigo, pdf, nombre, *, asunto=None, cuerpo=None):
        mensaje = EmailMessage()
        mensaje["From"] = self.remitente
        mensaje["To"] = destino
        mensaje["Subject"] = asunto or f"Cotización SEGCAL {codigo}"
        mensaje.set_content(cuerpo or f"Hola, adjuntamos la cotización {codigo} de SEGCAL. "
                            "Puedes responder a este correo si necesitas ayuda.")
        mensaje.add_attachment(pdf, maintype="application", subtype="pdf", filename=nombre)

        conexion = None
        enviando = False
        try:
            contexto = ssl.create_default_context()
            if self.seguridad == "SSL":
                conexion = smtplib.SMTP_SSL(self.host, self.puerto, timeout=8, context=contexto)
            else:
                conexion = smtplib.SMTP(self.host, self.puerto, timeout=8)
                conexion.starttls(context=contexto)
            if self.usuario:
                conexion.login(self.usuario, self.clave)
            enviando = True
            conexion.send_message(mensaje)
            return "ENVIADO"
        except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError):
            return "NO_ENVIADO"
        except (smtplib.SMTPException, OSError, ValueError):
            return "SIN_CONFIRMACION" if enviando else "NO_ENVIADO"
        finally:
            if conexion is not None:
                try:
                    conexion.close()
                except OSError:
                    pass


def _cliente(conn, cliente_id):
    fila = conn.execute(f"""
        SELECT c.*, {CORREO_CLIENTE_SQL} AS email
        FROM clientes c JOIN usuarios u ON u.id=c.usuario_id WHERE c.id=?
    """, (cliente_id,)).fetchone()
    return dict(fila) if fila else None


def _iso(fecha):
    return fecha.isoformat(timespec="seconds")


def _encolar(conn, cotizacion_id, pedido_id, destino, evento, detalle=None):
    ahora = _iso(datetime.now())
    conn.execute("""
        INSERT INTO envios_correo(cotizacion_id,pedido_id,destinatario,evento,detalle,estado,actualizado,proximo_intento)
        VALUES (?,?,?,?,?,'PENDIENTE',?,?) ON CONFLICT(cotizacion_id,destinatario) DO NOTHING
    """, (cotizacion_id, pedido_id, destino, evento, json.dumps(detalle or {}), ahora, ahora))


def encolar_cotizacion(conn, cliente_id, cotizacion_id):
    if _habilitado(os.environ):
        destino = destinatario(_cliente(conn, cliente_id))
        if destino:
            _encolar(conn, cotizacion_id, None, destino, "COTIZACION")


def encolar_pedido(conn, pedido_id, evento, ahora, fecha_desde=None, fecha_hasta=None):
    if not _habilitado(os.environ):
        return
    pedido = conn.execute("SELECT cliente_id,estado FROM pedidos WHERE id=?", (pedido_id,)).fetchone()
    destino = destinatario(_cliente(conn, pedido["cliente_id"]))
    if destino:
        detalle = {"estado": pedido["estado"], "actualizado": _iso(ahora),
                   "fecha_desde": fecha_desde, "fecha_hasta": fecha_hasta}
        _encolar(conn, None, pedido_id, destino, evento, detalle)


def _reservar(conn, id_envio=None):
    ahora = _iso(datetime.now())
    with transaccion(conn):
        if id_envio is None:
            envio = conn.execute("""
                SELECT * FROM envios_correo
                WHERE proximo_intento<=? AND estado IN ('PENDIENTE','NO_ENVIADO')
                ORDER BY id LIMIT 1
            """, (ahora,)).fetchone()
        else:
            envio = conn.execute(
                "SELECT * FROM envios_correo WHERE id=? AND estado IN ('PENDIENTE','NO_ENVIADO','OMITIDO')",
                (id_envio,)).fetchone()
        if envio:
            conn.execute("UPDATE envios_correo SET estado='ENVIANDO',intentos=intentos+1,actualizado=?,"
                         "proximo_intento=NULL WHERE id=?", (ahora, envio["id"]))
    return envio


def _despachar(conn, enviador, envio):
    # Importación diferida porque el motor registra los eventos dentro de su transacción.
    from . import generador_pdf, motor_reglas

    cot_id, pedido_id = envio["cotizacion_id"], envio["pedido_id"]
    tabla, objeto_id = ("cotizaciones", cot_id) if cot_id else ("pedidos", pedido_id)
    fila = conn.execute(f"SELECT cliente_id FROM {tabla} WHERE id=?", (objeto_id,)).fetchone()
    cliente = _cliente(conn, fila["cliente_id"]) if fila else None
    destino = envio["destinatario"]
    if destinatario(cliente) != destino:
        return "OMITIDO"
    if cot_id:
        cotizacion = motor_reglas._resumen_cotizacion(conn, cot_id)
        codigo = cotizacion["codigo"]
        return enviador.enviar(destino, codigo, generador_pdf.cotizacion_pdf(cotizacion, cliente),
                               f"cotizacion-{codigo}.pdf")

    pedido = motor_reglas._resumen_pedido(conn, pedido_id)
    cotizacion = motor_reglas._resumen_cotizacion(conn, pedido["cotizacion_id"])
    detalle = json.loads(envio["detalle"])
    pedido.update(estado=detalle["estado"], actualizado=detalle["actualizado"])
    codigo = pedido["codigo"]
    titulo, texto = EVENTOS_PEDIDO[envio["evento"]]
    cuerpo = (f"Hola, {texto} Pedido SEGCAL {codigo} · OC {pedido['oc_ref']}. "
              f"Actualización registrada el {detalle['actualizado'][:10]}. Adjuntamos el PDF.")
    desde, hasta = detalle["fecha_desde"], detalle["fecha_hasta"]
    if desde:
        ventana = f"del {desde} al {hasta}" if hasta and hasta != desde else desde
        cuerpo += f" Ventana estimada de entrega: {ventana}."
    return enviador.enviar(destino, codigo, generador_pdf.pedido_pdf(pedido, cotizacion, cliente),
                           f"pedido-{codigo}.pdf", asunto=f"{titulo} · SEGCAL {codigo}", cuerpo=cuerpo)


def _procesar(conn, enviador, envio, actor):
    try:
        estado = _despachar(conn, enviador, envio)
    except Exception:
        # Un fallo inesperado puede ocurrir después del envío. Evita repetirlo automáticamente.
        estado = "SIN_CONFIRMACION"
        _LOGGER.warning("No se pudo confirmar el envío comercial %s", envio["id"])
    ahora = datetime.now()
    intentos = envio["intentos"] + 1
    reintento = (_iso(ahora + timedelta(minutes=intentos)) if estado == "NO_ENVIADO" and intentos < 3 else None)
    cot_id, pedido_id = envio["cotizacion_id"], envio["pedido_id"]
    objeto = f"cotizacion:{cot_id}" if cot_id else f"pedido:{pedido_id}"
    accion = "ENVIAR_COTIZACION_CORREO" if cot_id else "ENVIAR_PEDIDO_CORREO"
    with transaccion(conn):
        conn.execute("UPDATE envios_correo SET estado=?,actualizado=?,proximo_intento=? WHERE id=?",
                     (estado, _iso(ahora), reintento, envio["id"]))
        registrar(conn, actor, accion, objeto, estado, {"evento": envio["evento"], "intento": intentos})
    return estado


def enviar_cotizacion_manual(conn, enviador, cotizacion_id, destino, actor):
    _encolar(conn, cotizacion_id, None, destino, "COTIZACION")
    actual = conn.execute("SELECT id,estado FROM envios_correo WHERE cotizacion_id=? AND destinatario=?",
                          (cotizacion_id, destino)).fetchone()
    envio = _reservar(conn, actual["id"])
    return _procesar(conn, enviador, envio, actor) if envio else actual["estado"]


def procesar_pendientes(conn, enviador):
    if not enviador.habilitado:
        return 0
    ahora = datetime.now()
    caducidad = _iso(ahora - timedelta(minutes=10))
    filtro = "estado='ENVIANDO' AND actualizado<?"
    if conn.execute(f"SELECT 1 FROM envios_correo WHERE {filtro} LIMIT 1", (caducidad,)).fetchone():
        conn.execute(f"UPDATE envios_correo SET estado='SIN_CONFIRMACION',actualizado=? WHERE {filtro}",
                     (_iso(ahora), caducidad))
    procesados = 0
    for _ in range(10):
        if not conn.execute("SELECT 1 FROM envios_correo WHERE proximo_intento<=? LIMIT 1",
                            (_iso(datetime.now()),)).fetchone():
            break
        envio = _reservar(conn)
        if not envio:
            break
        _procesar(conn, enviador, envio, "sistema:correo")
        procesados += 1
    return procesados


def iniciar_despachador(ruta_db, enviador):
    def despachar():
        while True:
            try:
                with closing(conectar(ruta_db)) as conn:
                    procesar_pendientes(conn, enviador)
            except Exception:
                _LOGGER.warning("No se pudo revisar la cola de correo comercial. Se reintentará.")
            sleep(3)

    Thread(target=despachar, name="correo-comercial", daemon=True).start()


def historial(conn, tipo, objeto_id):
    campo = "cotizacion_id" if tipo == "COTIZACION" else "pedido_id"
    filas = conn.execute(f"SELECT evento,estado,actualizado,proximo_intento FROM envios_correo "
                         f"WHERE {campo}=? ORDER BY id DESC LIMIT 5", (objeto_id,))
    return [dict(fila) | {
        "titulo": EVENTOS_PEDIDO.get(fila["evento"], ("Cotización",))[0],
        "resultado": ("Pendiente de reintento" if fila["estado"] == "NO_ENVIADO" and fila["proximo_intento"]
                      else ESTADOS[fila["estado"]]),
    } for fila in filas]
