"""Aplicación web local (Flask). Paso 2: acceso, roles y registro de clientes.

Seguridad aplicada:
  * La identidad sale SIEMPRE de la sesión firmada, nunca de parámetros ni del chat.
  * Cada petición vuelve a leer al usuario en la base: si se desactiva, pierde el acceso al instante.
  * CSRF: toda petición POST exige token de sesión.
  * Cookies HttpOnly + SameSite=Lax; cabeceras CSP/X-Frame-Options/nosniff.
  * Escucha solo en 127.0.0.1 (no expuesta a la red).
"""
import csv
import hashlib
import hmac
import io
import json
import os
import re
import secrets
from datetime import datetime, timedelta
from functools import wraps
from pathlib import Path
from urllib.parse import urlencode

from flask import (Flask, Response, abort, flash, g, redirect, render_template, request, send_file, session, url_for)

from . import chat_cliente_asesor, chat_reglas, chat_selector_asesor, chat_supervisor, config, consultas_chat, contactos as gestion_contactos, documentos_pdf, generador_pdf, ia, integraciones, inventario as inventario_hibrido, limpieza_demo, logistica_directa, motor_reglas as mr, notificaciones, notificaciones_internas, orquestador, panel, pdf_contacto, solicitudes, textos
from . import correo_cotizaciones
from .auth import (LimitadorIntentos, autenticar, actualizar_perfil_cliente, crear_cliente_visitante,
                   registrar_cliente)
from .bitacora import registrar
from .db import CORREO_CLIENTE_SQL, conectar, inicializar, transaccion
from .seed import ASESOR_EMAIL, TRABAJADOR_EMAIL, ampliar_catalogo_demo, asegurar_cuentas_internas, sembrar

HOME = {"cliente": "cliente_inicio", "asesor": "asesor_copiloto", "supervisor": "trabajador_inicio"}


def create_app(db_path=None, testing=False, interprete=None, flujos_activos=None):
    # Las pruebas usan ambos flujos de forma aislada del .env real, salvo que el test
    # indique explícitamente otro modo.
    modo_flujos = flujos_activos if flujos_activos is not None else (
        "ambos" if testing else config.FLUJOS_ACTIVOS
    )
    modo_flujos = str(modo_flujos).strip().lower()
    if modo_flujos not in config.FLUJOS_VALIDOS:
        permitidos = ", ".join(config.FLUJOS_VALIDOS)
        raise ValueError(f"FLUJOS_ACTIVOS debe ser uno de estos valores: {permitidos}.")

    app = Flask(__name__)
    if os.getenv("PC4_DETRAS_DE_PROXY") == "1":
        from werkzeug.middleware.proxy_fix import ProxyFix

        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=0, x_proto=0, x_prefix=1)
    app.config.update(
        SECRET_KEY=config.SECRET_KEY or secrets.token_hex(32),
        SESSION_COOKIE_NAME=os.getenv("SIE_COMERCIAL_COOKIE", "session"),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
        MAX_CONTENT_LENGTH=5 * 1024 * 1024,
        TESTING=testing,
        DB_PATH=db_path or config.DB_PATH,
        FLUJOS_ACTIVOS=modo_flujos,
        PERFILES_DEMO=(os.getenv("PC4_PERFILES_DEMO") == "1"
                       and config.MODO_DATOS in ("demo", "demo_completo", "logistica_demo")),
        COMERCIAL_REPOSICION_HABILITADA=(False if testing else config.COMERCIAL_REPOSICION_HABILITADA),
    )
    ruta_db = str(app.config["DB_PATH"])
    directorio_datos = Path(app.instance_path) if ruta_db == ":memory:" else Path(ruta_db).resolve().parent
    app.config["DOCUMENTOS_PDF_DIR"] = str(directorio_datos / "documentos_pdf")
    app.jinja_env.filters["neto"] = mr.unitario_neto
    app.extensions["limitador"] = LimitadorIntentos()
    enviador_correo = correo_cotizaciones.EnviadorSMTP(os.environ, testing)
    app.extensions["correo_cotizaciones"] = enviador_correo
    cliente_logistica = logistica_directa.ClienteLogistica(
        url="" if testing else config.SIE_LOGISTICA_URL,
        timeout=config.SIE_LOGISTICA_TIMEOUT,
        mapa_path=config.SIE_LOGISTICA_MAPA_PATH,
        api_key="" if testing else config.SIE_LOGISTICA_API_KEY,
        cache_segundos=config.SIE_LOGISTICA_CACHE_SEGUNDOS)
    app.extensions["logistica_directa"] = cliente_logistica
    inventario = inventario_hibrido.InventarioHibrido(
        url="" if testing else config.SIE_ORQUESTADOR_URL,
        timeout=config.SIE_ORQUESTADOR_TIMEOUT,
        api_key="" if testing else config.SIE_ORQUESTADOR_API_KEY,
        logistica=cliente_logistica,
    )
    app.extensions["inventario"] = inventario
    agentes_integrados = integraciones.crear_desde_config(testing=testing, logistica_directa=cliente_logistica)
    app.extensions["integraciones"] = agentes_integrados

    def stock_logistico_catalogo(refrescar=False):
        productos = [dict(r) for r in g.db.execute(
            "SELECT sku,codigo_fuente,descripcion FROM productos WHERE activo=1 ORDER BY descripcion,sku").fetchall()]
        return cliente_logistica.consultar_catalogo(productos, refrescar=refrescar)

    def adjuntar_stock_logistico(filas, stock_por_sku):
        no_disponible = {"estado": "NO_DISPONIBLE", "fuente": "SIN_RESULTADO",
                         "disponible": None, "cache": False}
        return [dict(f) | {"stock_logistica": stock_por_sku.get(str(f["sku"]).upper(), no_disponible)}
                for f in filas]

    def cerrar_si_completo(pid, orden):
        if not orden or not cliente_logistica.habilitado:
            return False
        parcial = g.db.execute("""
            SELECT p.id,p.codigo,p.oc_ref,p.estado,COALESCE(p.ruc_compromiso,c.ruc) cliente_ruc,
                   COALESCE(p.cliente_compromiso,c.empresa) cliente,q.numero cotizacion,q.version
            FROM pedidos p JOIN clientes c ON c.id=p.cliente_id JOIN cotizaciones q ON q.id=p.cotizacion_id
            WHERE p.id=? AND p.estado='ACEPTADO_PARCIAL'""", (pid,)).fetchone()
        if not parcial:
            return False
        try:
            from sie_pc4 import AgentesHTTP, cargar_mapa, verificar_expediente
            datos = dict(parcial, id_orden=orden, moneda="PEN")
            datos["items"] = [dict(r) for r in g.db.execute(
                "SELECT pr.sku,pr.unidad,pi.cantidad FROM pedido_items pi JOIN productos pr "
                "ON pr.id=pi.producto_id WHERE pi.pedido_id=?", (pid,))]
            datos["trazabilidad"] = dict(oc_ref=datos["oc_ref"], pedido_comercial=datos["codigo"],
                                          cotizacion=datos["cotizacion"], version=datos["version"])
            fuentes = AgentesHTTP("", config.SIE_LOGISTICA_URL, "")
            expediente = verificar_expediente(fuentes, orden, cargar_mapa(config.SIE_LOGISTICA_MAPA_PATH),
                                               pedido_local=datos)
            return mr.cerrar_parcial_verificado(g.db, pid, datos["codigo"], expediente)
        except (ImportError, OSError, ValueError, KeyError, TypeError):
            return False

    def actualizar_logistica_pedido(pedido, actor):
        pedido_id = pedido.get("pedido_id", pedido.get("id"))
        pedido_normalizado = dict(pedido) | {"pedido_id": pedido_id}
        id_orden = logistica_directa.id_orden_logistica(g.db, pedido_id)
        señal = agentes_integrados.logistica(pedido_id, pedido.get("codigo", ""), id_orden)
        resultado = integraciones.registrar_estado_logistico(g.db, pedido_normalizado, señal, actor)
        agentes_integrados.confirmar_evento_logistico(resultado)
        resultado["guias_despacho"] = integraciones.listar_guias_despacho(g.db, pedido_id)
        if (pedido.get("estado") == "ACEPTADO_PARCIAL"
                and any(guia.get("completo") for guia in resultado["guias_despacho"])
                and cerrar_si_completo(pedido_id, id_orden)):
            pedido["estado"] = "ACEPTADO"
        if id_orden and cliente_logistica.habilitado:
            try:
                eventos = cliente_logistica.eventos_entrega(id_orden)
            except Exception:  # noqa: BLE001 - la lectura de fechas es opcional y se reintenta luego
                eventos = []
            for evento in eventos:
                procesado = integraciones.registrar_evento_entrega_logistica(
                    g.db, pedido_normalizado, evento, actor, id_orden_esperada=id_orden)
                if not procesado.get("ok"):
                    continue
                cliente_logistica.confirmar_evento(evento.get("id_evento"))
                if procesado.get("tipo") == "ENTREGA_REAL":
                    resultado["estado"] = "ENTREGADO"
                    resultado["fuente"] = "LOGISTICA"
                    resultado["fecha_entrega_real"] = procesado["fecha_entrega_real"]
        reprogramacion = g.db.execute("""
            SELECT fecha_entrega_estimada FROM historial_entregas_logistica
            WHERE pedido_id=? AND tipo='REPROGRAMACION' ORDER BY id DESC LIMIT 1
        """, (pedido_id,)).fetchone()
        if reprogramacion:
            resultado["fecha_entrega_estimada"] = reprogramacion["fecha_entrega_estimada"]
        if pedido.get("cliente_id"):
            pedido["estimacion_entrega"] = mr.estimacion_entrega(
                g.db, "PEDIDO", pedido_id, pedido["cliente_id"])
        fechas = g.db.execute("SELECT fecha_limite_inicial,fecha_entrega_real FROM pedidos WHERE id=?",
                              (pedido_id,)).fetchone()
        if fechas:
            pedido["fecha_limite_inicial"] = fechas["fecha_limite_inicial"]
            pedido["fecha_entrega_real"] = fechas["fecha_entrega_real"]
            if fechas["fecha_entrega_real"]:
                resultado.update(estado="ENTREGADO", fecha_entrega_real=fechas["fecha_entrega_real"],
                                 incidencia=False, fuente="LOGISTICA")
        return resultado

    def actualizar_logistica_cliente(cliente_id, actor):
        if testing:
            return
        for pedido in mr.listar_pedidos(g.db, cliente_id):
            if pedido["estado"] in ("ACEPTADO", "ACEPTADO_PARCIAL"):
                actualizar_logistica_pedido(pedido, actor)

    @app.after_request
    def sincronizar_con_logistica(response):
        if (not testing and request.endpoint != "pedido_para_finanzas"
                and cliente_logistica.habilitado and getattr(g, "db", None) is not None):
            logistica_directa.sincronizar_pendientes(g.db, cliente_logistica)
        return response

    def orientar_consulta(texto, rol):
        clave = config.OPENAI_API_KEY if not testing and config.MODO_IA != "reglas" and not chat_reglas._parece_dato_personal(texto) else ""
        return consultas_chat.orientar(texto, rol, clave, config.OPENAI_CHAT_MODEL)

    def procesar_comercial(*args, **kwargs):
        kwargs["inventario"] = inventario
        kwargs["agentes_integrados"] = agentes_integrados
        return chat_reglas.procesar(*args, **kwargs)

    app.extensions["agentes"] = orquestador.crear_registro({"comercial": procesar_comercial})

    # Intérprete de texto libre (OpenAI). Sin clave, sin librería o con MODO_IA=reglas queda en None: modo guiado.
    # En pruebas nunca se lee la configuración real: o se inyecta un intérprete simulado o no hay IA.
    if interprete is not None or testing:
        app.extensions["interprete"], app.extensions["ia_descripcion"] = interprete, (
            "IA simulada (pruebas)" if interprete is not None else "modo guiado")
    else:
        app.extensions["interprete"], app.extensions["ia_descripcion"] = ia.crear_interprete(config)

    def estado_ia():
        itp = app.extensions["interprete"]
        if itp is None:
            return {"modo": "guiado"}
        if hasattr(itp, "estado"):
            return itp.estado()
        return {"modo": "openai", "disponible": True, "ultimo_fallo": None}

    def registrar_senal_financiera(cliente_id, resultado, actor, accion="CONSULTA_FINANZAS"):
        situacion = resultado.get("situacion", "NO_DISPONIBLE")
        fuente = resultado.get("fuente", "NO_DISPONIBLE")
        valida = situacion in ("AL_DIA", "MOROSO", "SIN_LINEA") and fuente in ("ORQUESTADOR", "LOCAL_SINTETICO")
        registrar(g.db, actor, accion, f"cliente:{cliente_id}", situacion,
                  {"fuente": fuente, "linea": resultado.get("linea_credito", "NO_AUTORIZADA"),
                   "cerca_limite": bool(resultado.get("cerca_limite"))})
        if valida and (situacion == "MOROSO" or resultado.get("cerca_limite")):
            mensaje = "Finanzas reporta una condición que requiere atención interna. Revisa la ficha antes de ofrecer crédito."
            for rol in ("asesor", "supervisor"):
                notificaciones_internas.crear_si_no_leida(
                    g.db, rol, cliente_id, "ALERTA_FINANCIERA", "Alerta financiera para revisar", mensaje,
                    "cliente", cliente_id)
        return valida

    def consultar_finanzas_desde_chat(cliente_id):
        clave = f"finanzas_chat_consultada_{cliente_id}"
        if session.get(clave):
            return False
        resultado = agentes_integrados.finanzas(cliente_id, g.usuario["email"])
        valida = registrar_senal_financiera(cliente_id, resultado, f"bot:cliente:{cliente_id}",
                                             "CONSULTA_FINANZAS_CHAT")
        session[clave] = True
        return valida and resultado.get("situacion") == "MOROSO"

    def guardar_pdf_desde_formulario(cliente_id, actor, rol, usuario_id=None):
        archivo = request.files.get("documento_pdf")
        tipo = request.form.get("tipo_documento", "")
        if not archivo or not archivo.filename:
            flash("Selecciona un PDF para adjuntarlo.", "error")
            return False
        contenido = archivo.stream.read(pdf_contacto.MAX_PDF_BYTES + 1)
        if len(contenido) > pdf_contacto.MAX_PDF_BYTES:
            flash("El PDF supera el límite de 2 MB.", "error")
            return False
        resultado = documentos_pdf.guardar(
            g.db, app.config["DOCUMENTOS_PDF_DIR"], cliente_id, tipo, archivo.filename, contenido,
            actor, rol, usuario_id,
        )
        if resultado.get("ok"):
            mensaje = documentos_pdf.mensaje_resumen(resultado["nombre"], resultado["resumen"])
            if rol in ("cliente", "visitante"):
                chat_reglas.responder_documento(g.db, cliente_id, mensaje)
            elif rol == "asesor":
                chat_reglas.responder_documento(g.db, cliente_id, mensaje, asesor_id=usuario_id)
            else:
                flash(mensaje, "ok")
            return True
        motivos = {
            "EXTENSION_INVALIDA": "Adjunta un archivo con extensión PDF.",
            "TIPO_INVALIDO": "Selecciona si el archivo es una cotización o una OC del cliente.",
            "FORMATO_INVALIDO": "El archivo no tiene un formato PDF válido.",
            "PDF_PROTEGIDO": "El PDF está protegido con contraseña. Guarda una copia sin contraseña y vuelve a adjuntarla.",
            "DEMASIADAS_PAGINAS": "El PDF supera el máximo de 6 páginas.",
            "NO_LEIBLE": "No pude leer el contenido del PDF. Guarda otra copia y vuelve a intentarlo.",
            "SIN_TEXTO": "El PDF parece escaneado o no contiene texto seleccionable. Por ahora, usa un PDF digital o escribe los datos en el chat.",
            "TAMANO_INVALIDO": "El PDF está vacío o supera el límite de 2 MB.",
            "LECTOR_NO_INSTALADO": "Falta instalar la dependencia de lectura PDF. Ejecuta pip install -r requirements.txt.",
        }
        flash(motivos.get(resultado.get("motivo"), "No pude leer el PDF. Revisa el archivo e inténtalo de nuevo."), "error")
        return False

    ERRORES_LECTURA_PDF = {
        "EXTENSION_INVALIDA": "Adjunta un archivo con extensión PDF.",
        "FORMATO_INVALIDO": "El archivo no tiene un formato PDF válido.",
        "PDF_PROTEGIDO": "El PDF está protegido con contraseña. Guarda una copia sin contraseña.",
        "DEMASIADAS_PAGINAS": "El PDF supera el máximo de 6 páginas.",
        "NO_LEIBLE": "No pude leer el contenido del PDF.",
        "SIN_TEXTO": "El PDF parece escaneado o sin texto seleccionable. Usa un PDF digital o ingresa los datos en el chat.",
        "TAMANO_INVALIDO": "El PDF está vacío o supera el límite de 2 MB.",
        "LECTOR_NO_INSTALADO": "Falta instalar la dependencia de lectura PDF.",
    }

    def procesar_pdf_comercial(cliente_id, actor, rol, usuario_id, registrar, redactar, despues=None, **extra):
        """Lee el PDF del formulario, ejecuta `registrar` y deja el resultado en el chat del cliente."""
        archivo = request.files.get("documento_pdf")
        if not archivo or not archivo.filename:
            flash("Selecciona el PDF.", "error")
            return False
        contenido = archivo.stream.read(pdf_contacto.MAX_PDF_BYTES + 1)
        if len(contenido) > pdf_contacto.MAX_PDF_BYTES:
            flash("El PDF supera el límite de 2 MB.", "error")
            return False
        resultado = registrar(g.db, app.config["DOCUMENTOS_PDF_DIR"], cliente_id, archivo.filename, contenido,
                              actor, rol, usuario_id, **extra)
        if resultado.get("motivo") in ERRORES_LECTURA_PDF:
            flash(ERRORES_LECTURA_PDF[resultado["motivo"]], "error")
            return False
        if despues and despues(resultado):
            resultado = resultado | {"formulario": True}
        mensaje = redactar(resultado)
        if rol == "asesor":
            chat_reglas.responder_documento(g.db, cliente_id, mensaje, asesor_id=usuario_id)
            flash(mensaje, "ok" if resultado.get("ok") else "error")
        else:
            chat_reglas.responder_documento(g.db, cliente_id, mensaje)
            if resultado.get("formulario"):
                # Se abre después de dejar el mensaje: el saludo inicial del chat no debe pisar este estado.
                chat_reglas.abrir_oc_pdf(g.db, cliente_id, resultado["cotizacion_id"], resultado["entrega_id"],
                                         resultado["oc_ref"], resultado.get("medio_pago"))
        return bool(resultado.get("ok"))

    def registrar_cotizacion_pdf_desde_formulario(cliente_id, actor, rol, usuario_id=None):
        return procesar_pdf_comercial(cliente_id, actor, rol, usuario_id, documentos_pdf.registrar_cotizacion,
                                      documentos_pdf.mensaje_registro_cotizacion)

    def registrar_oc_pdf_desde_formulario(cliente_id, actor, rol, usuario_id=None):
        # Solo el cliente completa la entrega en su chat; el asesor sigue viendo el resultado en su ficha.
        abre_formulario = (lambda r: bool(r.get("ok") and r.get("estado") == mr.PENDIENTE_ENTREGA
                                          and r.get("entrega_id"))) if rol != "asesor" else None
        return procesar_pdf_comercial(cliente_id, actor, rol, usuario_id, documentos_pdf.registrar_oc_pdf,
                                      documentos_pdf.mensaje_registro_oc, despues=abre_formulario,
                                      inventario=app.extensions["inventario"])

    # ------------------------------------------------------------ formatos de presentación
    ESTADO_COT = {"VIGENTE": "Vigente", "VENCIDA": "Vencida", "SUPERSEDIDA": "Reemplazada por una versión nueva",
                  "CONVERTIDA": "Convertida en pedido", "EXPIRADA": "Expirada al confirmar otra cotización"}
    ESTADO_PED = {"EN_VALIDACION": "En validación", "ACEPTADO": "Aceptado",
                  "ALTERNATIVA_PENDIENTE": "En revisión de SEGCAL (stock insuficiente)",
                  "ALTERNATIVA_PROPUESTA": "Alternativa de atención · esperando tu respuesta",
                  "ACEPTADO_PARCIAL": "Entrega parcial aceptada · saldo pendiente",
                  "RECHAZADO": "Rechazado", "CANCELADO": "Cancelado"}

    app.add_template_filter(textos.soles, "soles")

    @app.template_filter("medio_pago")
    def medio_pago_label(valor):
        return {"TARJETA": "Tarjeta", "EFECTIVO": "Efectivo", "CREDITO_15": "Crédito a 15 días",
                "CREDITO_30": "Crédito a 30 días", "PENDIENTE": "Pendiente de definir"}.get(
                    valor, "Pendiente de definir")

    @app.template_filter("fecha")
    def fecha(v):
        try:
            valor = datetime.fromisoformat(v)
            return valor.strftime("%d/%m/%Y" if len(v) == 10 else "%d/%m/%Y %H:%M")
        except (TypeError, ValueError):
            return "—"

    @app.template_filter("estado")
    def estado(v):
        return {**ESTADO_COT, **ESTADO_PED}.get(v, v)

    app.add_template_filter(textos.diferencia, "diferencia")

    @app.template_filter("dias_restantes")
    def dias_restantes(v):
        try:
            seg = (datetime.fromisoformat(v) - datetime.now()).total_seconds()
        except (TypeError, ValueError):
            return ""
        if seg <= 0:
            return "vencida"
        d = int(seg // 86400)
        return f"{d} día(s) restante(s)" if d >= 1 else "vence hoy"

    # El modo demo puede añadir productos a una base demo anterior. No mezclar catálogo demo en una base empresa.
    conn = conectar(app.config["DB_PATH"])
    inicializar(conn)
    if conn.execute("SELECT COUNT(*) n FROM usuarios").fetchone()["n"] == 0:
        modo_semilla = "demo" if testing else ("demo_completo" if config.MODO_DATOS == "demo" else config.MODO_DATOS)
        sembrar(conn, modo=modo_semilla)
    else:
        asegurar_cuentas_internas(conn)
        if not testing and config.MODO_DATOS == "demo":
            ampliar_catalogo_demo(conn)
    limpieza_demo.aplicar_limpieza_ejemplos(conn)
    limpieza_demo.aplicar_limpieza_chat_selector(conn)
    conn.close()
    if enviador_correo.habilitado:
        correo_cotizaciones.iniciar_despachador(app.config["DB_PATH"], enviador_correo)

    # ------------------------------------------------------------ ciclo de petición
    def flujo_clientes_activo():
        return app.config["FLUJOS_ACTIVOS"] in ("cliente_supervisor", "ambos")

    def flujo_asesor_activo():
        return app.config["FLUJOS_ACTIVOS"] in ("asesor_supervisor", "ambos")

    def rol_habilitado(rol):
        return (rol == "supervisor" or
                (rol == "cliente" and flujo_clientes_activo()) or
                (rol == "asesor" and (flujo_asesor_activo() or flujo_clientes_activo())))

    def inicio_endpoint(rol):
        if rol == "asesor" and flujo_clientes_activo() and not flujo_asesor_activo():
            return "asesor_mensajes"
        return HOME[rol]

    def asesor_solo_mensajes():
        return flujo_clientes_activo() and not flujo_asesor_activo()

    def perfiles_guardados():
        return session.get("perfiles_cliente_demo", []) if app.config["PERFILES_DEMO"] else []

    def guardar_perfil_cliente(usuario_id):
        if app.config["PERFILES_DEMO"]:
            perfiles = [uid for uid in perfiles_guardados() if uid != usuario_id]
            session["perfiles_cliente_demo"] = (perfiles + [usuario_id])[-8:]
            session.permanent = True

    def renovar_sesion_demo():
        # Las cuentas registradas se recuerdan en la cookie firmada de este navegador.
        # La identidad activa y el token CSRF se renuevan con cada cambio.
        guardados = perfiles_guardados()
        session.clear()
        if guardados:
            session["perfiles_cliente_demo"] = guardados
            session.permanent = True

    def perfiles_disponibles():
        guardados = perfiles_guardados()
        marcadores = ",".join("?" for _ in guardados) or "NULL"
        return [fila for fila in g.db.execute(f"""
            SELECT u.id, u.rol, c.empresa,
                   CASE WHEN c.sintetico=0 THEN u.email ELSE '' END AS correo_cuenta
            FROM usuarios u
            LEFT JOIN clientes c ON c.usuario_id=u.id
            WHERE u.activo=1 AND (
                (u.rol='asesor' AND u.email=?) OR (u.rol='supervisor' AND u.email=?) OR
                (u.rol='cliente' AND c.archivado=0 AND c.es_visitante=0
                 AND (c.sintetico=1 OR u.id IN ({marcadores})))
            )
            ORDER BY u.rol DESC, c.empresa COLLATE NOCASE, u.id
        """, (ASESOR_EMAIL, TRABAJADOR_EMAIL, *guardados)) if rol_habilitado(fila["rol"])]

    endpoints_cliente_publicos = {"raiz", "asistente", "asistente_reiniciar", "cotizar_manual",
                                  "registro", "catalogo_publico"}

    @app.get("/api/finanzas/pedidos/<id_orden>")
    def pedido_para_finanzas(id_orden):
        token = os.environ.get("SIE_FINANZAS_TOKEN", "")
        recibido = request.headers.get("Authorization", "").encode()
        if not token or not hmac.compare_digest(recibido, f"Bearer {token}".encode()):
            abort(401)
        if not re.fullmatch(r"\d{4}-\d{6}", id_orden):
            abort(404)
        candidatos = g.db.execute("""
            SELECT p.id, p.codigo, p.oc_ref, p.creado, p.medio_pago, p.estado,
                   c.id AS cliente_id, COALESCE(p.cliente_compromiso,c.empresa) AS cliente,
                   COALESCE(p.ruc_compromiso,c.ruc) AS cliente_ruc,
                   c.telefono AS cliente_telefono, p.entrega_json, q.id AS cotizacion_id,
                   q.numero AS cotizacion, q.version, q.descuento_pct, q.dias_credito, q.total
            FROM pedidos p JOIN clientes c ON c.id=p.cliente_id
            JOIN cotizaciones q ON q.id=p.cotizacion_id
            WHERE p.oc_ref=? OR (substr(p.creado, 1, 4)=? AND p.oc_ref LIKE ?)
        """, (id_orden, id_orden[:4], f"%{int(id_orden[5:])}")).fetchall()
        pedidos = [p for p in candidatos if logistica_directa.id_orden_desde_referencia(
            p["oc_ref"], p["creado"]) == id_orden]
        if len(pedidos) > 1:
            abort(409)
        if pedidos and pedidos[0]["estado"] == "ACEPTADO_PARCIAL" and cerrar_si_completo(pedidos[0]["id"], id_orden):
            pedidos = [dict(pedidos[0], estado="ACEPTADO")]
        if not pedidos or pedidos[0]["estado"] != "ACEPTADO":
            abort(404)
        pedido = dict(pedidos[0])
        pedido["entrega"] = json.loads(pedido.pop("entrega_json"))
        lineas = g.db.execute("""
            SELECT pr.sku, pr.descripcion, pr.unidad, pi.cantidad, ci.precio_unitario
            FROM pedido_items pi JOIN productos pr ON pr.id=pi.producto_id
            JOIN cotizacion_items ci ON ci.producto_id=pi.producto_id AND ci.cotizacion_id=?
            WHERE pi.pedido_id=? ORDER BY pi.id
        """, (pedido["cotizacion_id"], pedido["id"])).fetchall()
        vinculacion = {"oc_ref": pedido["oc_ref"], "pedido_comercial": pedido["codigo"],
                       "cotizacion": pedido["cotizacion"], "version": pedido["version"]}
        datos = {**pedido, "id_orden": id_orden, "moneda": "PEN", "items": [dict(l) for l in lineas],
                 "trazabilidad": vinculacion}
        if pedido["medio_pago"] in ("CREDITO_15", "CREDITO_30"):
            aprobacion = g.db.execute("""
                SELECT e.id, e.resuelto_en
                FROM cotizaciones q JOIN escalamientos e ON e.id=q.aprobacion_ref
                JOIN cotizaciones origen ON origen.id=e.cotizacion_id
                WHERE q.cliente_id=? AND q.numero=? AND q.version<=?
                  AND q.condicion_pago='credito' AND q.dias_credito=?
                  AND e.cliente_id=q.cliente_id AND e.tipo='CREDITO' AND e.estado='RESUELTO'
                  AND e.decision='APROBAR' AND origen.numero=q.numero AND origen.version<q.version
                ORDER BY q.version DESC LIMIT 1
            """, (pedido["cliente_id"], pedido["cotizacion"], pedido["version"], pedido["dias_credito"])).fetchone()
            datos["credito"] = {"dias": pedido["dias_credito"], "aprobacion_comercial": (
                {"referencia": f"ESC-{aprobacion['id']:04d}", "fecha": aprobacion["resuelto_en"]} if aprobacion else None)}
        return datos

    @app.before_request
    def cargar_usuario():
        g.db = conectar(app.config["DB_PATH"])
        g.usuario = None
        if request.endpoint == "pedido_para_finanzas":
            return
        if not app.config["PERFILES_DEMO"]:
            session.pop("perfiles_cliente_demo", None)
            if session.get("perfil_demo"):
                session.clear()
        uid = session.get("uid")
        if uid:
            f = g.db.execute(f"SELECT u.id, {CORREO_CLIENTE_SQL} AS email, u.rol, c.id AS cliente_id, c.empresa FROM usuarios u"
                             " LEFT JOIN clientes c ON c.usuario_id=u.id WHERE u.id=? AND u.activo=1", (uid,)).fetchone()
            if f:
                g.usuario = dict(f)
            else:
                session.clear()
        if request.method == "POST":
            enviado = request.form.get("csrf_token", "")
            esperado = session.get("csrf", "")
            if not esperado or not hmac.compare_digest(enviado, esperado):
                abort(400)

        if not flujo_clientes_activo():
            # Impide que una sesión anónima anterior reviva al desactivar el flujo.
            session.pop("visitante_cliente_id", None)

        if g.usuario and not rol_habilitado(g.usuario["rol"]):
            session.clear()
            g.usuario = None
            if request.endpoint != "login":
                return redirect(url_for("login"))

        if g.usuario and g.usuario["rol"] == "asesor" and asesor_solo_mensajes():
            endpoint = request.endpoint or ""
            puede_atender_mensajes = (endpoint.startswith("asesor_mensaje") or
                                      endpoint.startswith("notificaciones_internas") or
                                      endpoint in ("login", "logout", "cambiar_perfil_demo", "ayuda_cuenta", "static"))
            if not puede_atender_mensajes:
                return redirect(url_for("asesor_mensajes"))

        if request.endpoint in endpoints_cliente_publicos and not flujo_clientes_activo():
            if g.usuario:
                return redirect(url_for(inicio_endpoint(g.usuario["rol"])))
            return redirect(url_for("login"))

        if (g.usuario and request.method == "GET" and request.endpoint != "static"
                and not testing and cliente_logistica.habilitado):
            try:
                g.pendientes_logistica = cliente_logistica.pendientes_ventas()
            except (OSError, ValueError, TypeError):
                g.pendientes_logistica = {}
            if g.pendientes_logistica:
                sql = "SELECT id,codigo,estado,cliente_id,oc_ref,creado FROM pedidos WHERE estado IN ('ACEPTADO','ACEPTADO_PARCIAL')"
                params = ()
                if g.usuario["rol"] == "cliente":
                    sql += " AND cliente_id=?"
                    params = (g.usuario["cliente_id"],)
                for fila in g.db.execute(sql, params).fetchall():
                    orden = logistica_directa.id_orden_desde_referencia(fila["oc_ref"], fila["creado"])
                    if orden in g.pendientes_logistica:
                        actualizar_logistica_pedido(dict(fila), "sistema")
                        g.pendientes_logistica.pop(orden, None)

    @app.get("/avisos/contador")
    def contador_avisos():
        if not g.usuario:
            abort(401)
        if g.usuario["rol"] == "cliente":
            total = notificaciones.no_leidas(g.db, g.usuario["cliente_id"])
        else:
            total = notificaciones_internas.no_leidas(g.db, g.usuario["id"])
        return {"total": total}, 200, {"Cache-Control": "no-store"}

    @app.teardown_request
    def cerrar_db(_exc):
        db = g.pop("db", None)
        if db is not None:
            db.close()

    @app.after_request
    def cabeceras(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "same-origin"
        resp.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; frame-ancestors 'none'"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.context_processor
    def contexto():
        def csrf_token():
            if "csrf" not in session:
                session["csrf"] = secrets.token_hex(16)
            return session["csrf"]
        def historial_correo(tipo, objeto_id):
            return correo_cotizaciones.historial(g.db, tipo, objeto_id)
        u = g.get("usuario")
        n_abiertos = panel.abiertos(g.db) if u and u["rol"] == "supervisor" else 0
        n_solicitudes = panel.solicitudes_web_nuevas(g.db) if u and u["rol"] == "supervisor" else 0
        n_notificaciones = notificaciones.no_leidas(g.db, u["cliente_id"]) if u and u["rol"] == "cliente" else 0
        n_notificaciones_internas = notificaciones_internas.no_leidas(g.db, u["id"]) if u and u["rol"] in ("asesor", "supervisor") else 0
        n_mensajes_asesor = chat_cliente_asesor.mensajes_sin_leer(g.db, u["id"]) if u and u["rol"] == "asesor" else 0
        controles_comerciales = mr.controles_comerciales(g.db)
        fecha_hoy = datetime.now().date()
        modo_datos = "empresa" if config.MODO_DATOS == "empresa" and not testing else "demo"
        return {"csrf_token": csrf_token, "historial_correo": historial_correo,
                "usuario": u, "n_abiertos": n_abiertos,
                "n_solicitudes": n_solicitudes, "n_notificaciones": n_notificaciones,
                "n_notificaciones_internas": n_notificaciones_internas,
                "n_mensajes_asesor": n_mensajes_asesor, "modo_datos": modo_datos,
                "flujo_clientes_activo": flujo_clientes_activo(),
                "flujo_asesor_activo": flujo_asesor_activo(),
                "confirmar_entrega_oc": config.CONFIRMAR_ENTREGA_OC,
                "perfiles_demo": app.config["PERFILES_DEMO"],
                "perfiles_disponibles": perfiles_disponibles() if app.config["PERFILES_DEMO"] else (),
                "solicitudes_descuento_habilitadas": controles_comerciales["DESCUENTO"],
                "solicitudes_credito_habilitadas": controles_comerciales["CREDITO"],
                "comercial_reposicion_habilitada": app.config["COMERCIAL_REPOSICION_HABILITADA"],
                "fecha_hoy": fecha_hoy.isoformat()}

    def requiere_rol(rol):
        return requiere_roles(rol)

    def requiere_roles(*roles):
        def deco(fn):
            @wraps(fn)
            def interno(*a, **k):
                if not g.usuario:
                    return redirect(url_for("login"))
                if g.usuario["rol"] not in roles:
                    abort(403)
                return fn(*a, **k)
            return interno
        return deco

    @app.get("/ayuda")
    @requiere_roles("cliente", "asesor", "supervisor")
    def ayuda_cuenta():
        return render_template("ayuda_cuenta.html")

    # ------------------------------------------------------------ rutas públicas
    @app.get("/")
    def raiz():
        if g.usuario:
            return redirect(url_for(inicio_endpoint(g.usuario["rol"])))
        return render_template("inicio_publico.html")

    def cliente_visitante_id(crear=False):
        cid = session.get("visitante_cliente_id")
        if cid:
            fila = g.db.execute("SELECT id FROM clientes WHERE id=? AND es_visitante=1", (cid,)).fetchone()
            if fila:
                return cid
            session.pop("visitante_cliente_id", None)
        if not crear:
            return None
        cid = crear_cliente_visitante(g.db)
        session["visitante_cliente_id"] = cid
        session.permanent = True
        return cid

    @app.route("/asistente", methods=["GET", "POST"])
    def asistente():
        if g.usuario:
            return redirect(url_for(inicio_endpoint(g.usuario["rol"])) if g.usuario["rol"] != "cliente"
                            else url_for("cliente_chat"))
        if request.method == "POST":
            cid = cliente_visitante_id(crear=True)
            accion = request.form.get("accion", "")
            campos = {k: v[:250] if k.startswith("entrega_") else v[:80]
                      for k, v in request.form.items() if k not in ("csrf_token", "accion")}
            if accion == "adjuntar_documento":
                guardar_pdf_desde_formulario(cid, f"visitante:{cid}", "visitante")
                return redirect(url_for("asistente") + "#ultimo")
            if accion == "pdf_datos":
                archivo = request.files.get("datos_pdf")
                if not archivo or not archivo.filename:
                    lectura = {"ok": False, "motivo": "ARCHIVO_REQUERIDO"}
                else:
                    contenido = archivo.stream.read(pdf_contacto.MAX_PDF_BYTES + 1)
                    lectura = pdf_contacto.extraer_datos_contacto(contenido)
                campos["resultado_pdf"] = json.dumps(lectura, ensure_ascii=False)
            if accion:
                chat_reglas.procesar(g.db, cid, accion=accion, form=campos, visitante=True,
                                     inventario=app.extensions["inventario"])
            else:
                chat_reglas.procesar(g.db, cid, texto=request.form.get("texto", ""), visitante=True,
                                     interprete=app.extensions["interprete"],
                                     inventario=app.extensions["inventario"])
            return redirect(url_for("asistente") + "#ultimo")
        cid = cliente_visitante_id()
        if cid:
            chat_reglas.iniciar(g.db, cid)
            mensajes, op = chat_reglas.historial(g.db, cid), chat_reglas.opciones(g.db, cid)
            perfil = g.db.execute("SELECT empresa, representante, acepta_contacto FROM clientes WHERE id=?", (cid,)).fetchone()
        else:
            mensajes = [{"rol": "bot", "texto": ("¡Hola! Soy el asistente comercial de SEGCAL. Dime qué producto y cantidad "
                                                     "necesitas, y te ayudaré a preparar una cotización. Antes de pedir tus datos "
                                                     "te explicaré cómo se usarán.")}]
            op = {"estado": "MENU", "botones": [("armar", "Armar cotización"), ("catalogo", "Ver catálogo")],
                  "texto": "Ejemplo: necesito 3 cascos blancos…", "form": None}
            perfil = None
        archivos_pdf = documentos_pdf.listar(g.db, cid) if cid else []
        return render_template("cliente_chat.html", mensajes=mensajes, op=op, limite=chat_reglas.MAX_TEXTO,
                               ia=estado_ia(), perfil=perfil, visitante=True, archivos_pdf=archivos_pdf)

    @app.post("/asistente/reiniciar")
    def asistente_reiniciar():
        if g.usuario:
            return redirect(url_for("cliente_chat") if g.usuario["rol"] == "cliente"
                            else url_for(inicio_endpoint(g.usuario["rol"])))
        cid = cliente_visitante_id()
        if cid:
            chat_reglas.reiniciar(g.db, cid)
        return redirect(url_for("asistente") + "#ultimo")

    @app.route("/cotizar", methods=["GET", "POST"])
    def cotizar_manual():
        if g.usuario and g.usuario["rol"] != "cliente":
            return redirect(url_for(inicio_endpoint(g.usuario["rol"])))
        if request.method == "POST":
            cid = g.usuario["cliente_id"] if g.usuario else cliente_visitante_id(crear=True)
            skus, cantidades = request.form.getlist("sku"), request.form.getlist("cantidad")
            items = [{"sku": sku, "cantidad": cantidad} for sku, cantidad in zip(skus[:8], cantidades[:8])]
            r = chat_reglas.importar_borrador(g.db, cid, items)
            if not r["ok"]:
                flash("Selecciona entre 1 y 8 productos con cantidades válidas.", "error")
                return redirect(url_for("cotizar_manual"))
            return redirect(url_for("cliente_chat") if g.usuario else url_for("asistente") + "#ultimo")
        producto_id = request.args.get("producto", "")[:20]
        seleccionado = g.db.execute("SELECT sku FROM productos WHERE id=? AND activo=1", (producto_id,)).fetchone()
        productos = g.db.execute(
            "SELECT sku,descripcion,categoria,talla,unidad FROM productos WHERE activo=1 ORDER BY categoria,descripcion,talla"
        ).fetchall()
        return render_template("cotizar_manual.html", productos=[dict(p) for p in productos],
                               seleccionado=seleccionado["sku"] if seleccionado else "")

    def _productos_publicos():
        filas = g.db.execute("SELECT id, descripcion, categoria, talla, unidad FROM productos "
                              "WHERE activo=1 ORDER BY categoria, descripcion, talla").fetchall()
        return [dict(f) for f in filas]

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if g.usuario:
            return redirect(url_for(inicio_endpoint(g.usuario["rol"])))
        if app.config["PERFILES_DEMO"] and request.method == "GET" and request.args.get("cuenta") != "1":
            if flujo_clientes_activo():
                return redirect(url_for("raiz", _anchor="perfil-demo"))
            return render_template("login.html", mostrar_perfiles=True)
        if request.method == "POST":
            r = autenticar(g.db, request.form.get("email", ""), request.form.get("password", ""),
                           app.extensions["limitador"])
            if r["ok"]:
                rol = r["usuario"]["rol"]
                if not rol_habilitado(rol):
                    flash("El flujo correspondiente a esta cuenta está desactivado.", "error")
                    return render_template("login.html", email=request.form.get("email", "")[:120]), 403
                renovar_sesion_demo()
                session["uid"] = r["usuario"]["id"]
                session.permanent = True
                if rol == "cliente":
                    guardar_perfil_cliente(r["usuario"]["id"])
                return redirect(url_for(inicio_endpoint(r["usuario"]["rol"])))
            if r["motivo"] == "BLOQUEADO":
                flash("Demasiados intentos fallidos. Espera unos minutos e inténtalo de nuevo.", "error")
            else:
                flash("Correo o contraseña incorrectos.", "error")
            return render_template("login.html", email=request.form.get("email", "")[:120]), 401
        return render_template("login.html", email="")

    @app.post("/perfiles-demo")
    def cambiar_perfil_demo():
        if not app.config["PERFILES_DEMO"]:
            abort(404)
        elegido = request.form.get("perfil", "")
        perfil = next((fila for fila in perfiles_disponibles() if str(fila["id"]) == elegido), None)
        if not perfil:
            flash("Ese perfil de prueba no está disponible. Elige otro de la lista.", "error")
            return redirect(url_for("raiz") if flujo_clientes_activo() else url_for("login"))
        anterior = g.usuario["id"] if g.usuario else None
        registrar(g.db, f"demo:{anterior}" if anterior else "demo:visitante", "ELEGIR_PERFIL_DEMO",
                  f"usuario:{perfil['id']}", "OK", {"rol": perfil["rol"]})
        renovar_sesion_demo()
        session["uid"] = perfil["id"]
        session["perfil_demo"] = True
        session.permanent = True
        return redirect(url_for(inicio_endpoint(perfil["rol"])))

    @app.route("/registro", methods=["GET", "POST"])
    def registro():
        if g.usuario:
            return redirect(url_for(inicio_endpoint(g.usuario["rol"])))
        if request.method == "POST":
            r = registrar_cliente(g.db, request.form)     # el rol NO se lee del formulario
            if r["ok"]:
                if app.config["PERFILES_DEMO"]:
                    guardar_perfil_cliente(r["usuario_id"])
                    flash("Cuenta creada. Ya puedes elegirla en el menú de perfiles de este navegador.", "ok")
                    return redirect(url_for("raiz", _anchor="perfil-demo"))
                flash("Cuenta creada. Ya puedes iniciar sesión.", "ok")
                return redirect(url_for("login"))
            valores = {k: request.form.get(k, "")[:200] for k in ("email", "empresa", "ruc", "direccion", "telefono", "representante")}
            return render_template("registro.html", errores=r["errores"], v=valores), 400
        return render_template("registro.html", errores={}, v={})

    @app.post("/logout")
    def logout():
        if g.usuario:
            with transaccion(g.db):
                registrar(g.db, f"{g.usuario['rol']}:{g.usuario['cliente_id'] or g.usuario['id']}", "LOGOUT",
                          f"usuario:{g.usuario['id']}", "OK")
        if app.config["PERFILES_DEMO"] and flujo_clientes_activo():
            renovar_sesion_demo()
            return redirect(url_for("raiz"))
        session.clear()
        return redirect(url_for("login"))

    # ------------------------------------------------------------ áreas por rol (contenido en pasos 3-5)
    @app.get("/cliente")
    @requiere_rol("cliente")
    def cliente_inicio():
        cid = g.usuario["cliente_id"]                      # siempre de la sesión
        cots = mr.listar_cotizaciones(g.db, cid)
        peds = mr.listar_pedidos(g.db, cid)
        empresa = g.db.execute("SELECT * FROM clientes WHERE id=?", (cid,)).fetchone()
        por_responder = [p for p in peds if p["estado"] == "ALTERNATIVA_PROPUESTA"]
        vigentes = [c for c in cots if c["estado"] == "VIGENTE"]
        return render_template("cliente_inicio.html", empresa=empresa, n_cot=len(cots), n_ped=len(peds),
                               n_vigentes=len(vigentes), por_responder=por_responder)

    @app.get("/cliente/chat")
    @requiere_rol("cliente")
    def cliente_chat():
        cid = g.usuario["cliente_id"]                      # siempre de la sesión
        chat_reglas.iniciar(g.db, cid)
        perfil = g.db.execute("SELECT empresa, representante FROM clientes WHERE id=?", (cid,)).fetchone()
        mensajes_cliente_asesor = []
        if flujo_clientes_activo() and chat_cliente_asesor.cliente_con_portal(g.db, cid):
            mensajes_cliente_asesor = chat_cliente_asesor.historial(g.db, cid)
            chat_cliente_asesor.marcar_leidos(g.db, cid, "cliente")
            g.db.execute("UPDATE notificaciones SET leida=1 WHERE cliente_id=? AND tipo='ASESOR_MENSAJE' AND leida=0",
                         (cid,))
        return render_template("cliente_chat.html", mensajes=chat_reglas.historial(g.db, cid),
                               op=chat_reglas.opciones(g.db, cid), limite=chat_reglas.MAX_TEXTO, ia=estado_ia(),
                               perfil=perfil, visitante=False, archivos_pdf=documentos_pdf.listar(g.db, cid),
                               mensajes_cliente_asesor=mensajes_cliente_asesor)

    @app.post("/cliente/chat")
    @requiere_rol("cliente")
    def cliente_chat_enviar():
        cid = g.usuario["cliente_id"]
        accion = request.form.get("accion", "")
        texto = request.form.get("texto", "")
        recordatorio_financiero = consultar_finanzas_desde_chat(cid) if accion or texto.strip() else False
        if accion:
            campos = {k: v[:250] if k.startswith("entrega_") else v[:80]
                      for k, v in request.form.items() if k not in ("csrf_token", "accion")}
            orquestador.ejecutar(app.extensions["agentes"], "comercial", g.db, cid, accion=accion, form=campos,
                                 recordatorio_financiero=recordatorio_financiero)
        else:
            orquestador.ejecutar(app.extensions["agentes"], "comercial", g.db, cid,
                                 texto=texto, interprete=app.extensions["interprete"],
                                 recordatorio_financiero=recordatorio_financiero)
        return redirect(url_for("cliente_chat") + "#ultimo")

    @app.post("/cliente/chat/asesor")
    @requiere_rol("cliente")
    def cliente_chat_asesor_enviar():
        cliente_id = g.usuario["cliente_id"]
        resultado = {"ok": False}
        if flujo_clientes_activo():
            with transaccion(g.db):
                resultado = chat_cliente_asesor.enviar(
                    g.db, cliente_id, g.usuario["id"], "cliente", request.form.get("texto", ""))
                if resultado.get("ok"):
                    cliente = chat_cliente_asesor.cliente_con_portal(g.db, cliente_id)
                    notificaciones_internas.crear_si_no_leida(
                        g.db, "asesor", cliente_id, "MENSAJE_CLIENTE",
                        f"Nuevo mensaje de {cliente['empresa']}",
                        "Un cliente te envió un mensaje desde el portal.",
                        "cliente", cliente_id)
        if not resultado.get("ok"):
            flash("No se pudo enviar el mensaje. Revisa que tenga contenido y no supere 1000 caracteres.", "error")
        return redirect(url_for("cliente_chat") + "#chat-cliente-asesor")

    @app.post("/cliente/chat/documentos")
    @requiere_rol("cliente")
    def cliente_chat_documentos():
        cliente_id = g.usuario["cliente_id"]
        guardar_pdf_desde_formulario(cliente_id, f"cliente:{cliente_id}", "cliente", g.usuario["id"])
        return redirect(url_for("cliente_chat") + "#ultimo")

    @app.post("/cliente/chat/cotizacion-pdf")
    @requiere_rol("cliente")
    def cliente_chat_cotizacion_pdf():
        cliente_id = g.usuario["cliente_id"]
        registrar_cotizacion_pdf_desde_formulario(cliente_id, f"cliente:{cliente_id}", "cliente", g.usuario["id"])
        return redirect(url_for("cliente_chat") + "#ultimo")

    @app.post("/cliente/chat/oc-pdf")
    @requiere_rol("cliente")
    def cliente_chat_oc_pdf():
        cliente_id = g.usuario["cliente_id"]
        registrar_oc_pdf_desde_formulario(cliente_id, f"cliente:{cliente_id}", "cliente", g.usuario["id"])
        return redirect(url_for("cliente_chat") + "#ultimo")

    @app.post("/cliente/chat/reiniciar")
    @requiere_rol("cliente")
    def cliente_chat_reiniciar():
        chat_reglas.reiniciar(g.db, g.usuario["cliente_id"])
        return redirect(url_for("cliente_chat") + "#ultimo")

    @app.get("/cliente/catalogo")
    @requiere_rol("cliente")
    def cliente_catalogo():
        return _render_catalogo()

    @app.get("/catalogo")
    def catalogo_publico():
        return _render_catalogo()

    def _render_catalogo():
        q = request.args.get("q", "").strip()[:60]
        cat = request.args.get("categoria", "").strip()[:60]
        talla = request.args.get("talla", "").strip()[:40]
        unidad = request.args.get("unidad", "").strip()[:30]
        encontrados = mr.listar_catalogo(g.db, q or None, cat or None, talla or None, unidad or None)
        # La vista pública recibe solo datos descriptivos; no recibe SKU, precio ni cantidades de inventario.
        ids_por_sku = {r["sku"]: dict(r) for r in g.db.execute(
            "SELECT id,sku,codigo_fuente FROM productos WHERE activo=1")}
        grupos = {}
        for p in encontrados:
            registro = ids_por_sku[p["sku"]]
            clave = registro["codigo_fuente"] or p["sku"]
            grupo = grupos.setdefault(clave, {"categoria": p["categoria"], "descripcion": p["descripcion"], "variantes": []})
            grupo["variantes"].append({"id": registro["id"], "descripcion": p["descripcion"], "talla": p["talla"]})
        productos = list(grupos.values())
        for p in productos:
            # Las variantes de talla se muestran agrupadas; al elegir, cada una conserva su propio registro interno.
            base = re.sub(r"\s+(?:TALLA\s*)?(?:T\s*)?(?:\d{1,2}|S|M|L|XL|XXL)$", "", p["descripcion"], flags=re.I).strip(" -")
            if base:
                p["descripcion"] = base
        categorias = [r["categoria"] for r in g.db.execute(
            "SELECT DISTINCT categoria FROM productos WHERE activo=1 ORDER BY categoria").fetchall()]
        tallas = [r["talla"] for r in g.db.execute(
            "SELECT DISTINCT talla FROM productos WHERE activo=1 ORDER BY talla").fetchall()]
        unidades = [r["unidad"] for r in g.db.execute(
            "SELECT DISTINCT unidad FROM productos WHERE activo=1 ORDER BY unidad").fetchall()]
        return render_template("cliente_catalogo.html", productos=productos, categorias=categorias,
                               total_variantes=len(encontrados),
                               tallas=tallas, unidades=unidades, q=q, cat=cat, talla=talla, unidad=unidad)

    @app.route("/cliente/perfil", methods=["GET", "POST"])
    @requiere_rol("cliente")
    def cliente_perfil():
        if request.method == "POST":
            r = actualizar_perfil_cliente(g.db, g.usuario["id"], request.form)
            if r["ok"]:
                flash("Tus datos se actualizaron.", "ok")
                return redirect(url_for("cliente_perfil"))
            valores = {k: request.form.get(k, "")[:200] for k in
                       ("empresa", "ruc", "direccion", "telefono", "representante")}
            valores["email"] = request.form.get("email", g.usuario["email"])[:120]
            errores = r.get("errores", {})
            if r.get("motivo") == "NO_AUTORIZADO":
                abort(403)
        else:
            fila = g.db.execute("SELECT empresa,ruc,direccion,telefono,representante FROM clientes WHERE id=?",
                                (g.usuario["cliente_id"],)).fetchone()
            if not fila:
                abort(404)
            valores, errores = dict(fila) | {"email": g.usuario["email"]}, {}
        return render_template("cliente_perfil.html", v=valores, errores=errores)

    @app.get("/cliente/cotizaciones")
    @requiere_rol("cliente")
    def cliente_cotizaciones():
        estado = request.args.get("estado", "")
        estados = ("VIGENTE", "VENCIDA", "SUPERSEDIDA", "CONVERTIDA", "EXPIRADA")
        estado = estado if estado in estados else ""
        q = request.args.get("q", "").strip()[:60]
        solo_ultima = request.args.get("versiones", "") == "ultima"
        cliente_id = g.usuario["cliente_id"]
        cotizaciones = mr.listar_cotizaciones(g.db, cliente_id, estado=estado or None, q=q or None,
                                               solo_ultima=solo_ultima)
        for cot in cotizaciones:
            pedido_id = mr.pedido_de_cotizacion(g.db, cot["cotizacion_id"], cliente_id)
            cot["pedido"] = mr.obtener_pedido(g.db, pedido_id, cliente_id) if pedido_id else None
            cot["estimacion_entrega"] = mr.estimacion_entrega(
                g.db, "PEDIDO", pedido_id, cliente_id) if pedido_id else None
            if cot["estimacion_entrega"] is None:
                cot["estimacion_entrega"] = mr.estimacion_entrega(
                    g.db, "COTIZACION", cot["cotizacion_id"], cliente_id)
        hay_cotizaciones = g.db.execute("SELECT 1 FROM cotizaciones WHERE cliente_id=? LIMIT 1",
                                        (cliente_id,)).fetchone() is not None
        return render_template("cliente_cotizaciones.html", cotizaciones=cotizaciones, estado=estado,
                               estados=estados, q=q, solo_ultima=solo_ultima, hay_cotizaciones=hay_cotizaciones)

    @app.get("/cliente/cotizaciones/<int:cot_id>")
    @requiere_rol("cliente")
    def cliente_cotizacion(cot_id):
        cid = g.usuario["cliente_id"]
        mr.refrescar_vencimientos(g.db)
        cot = mr.obtener_cotizacion(g.db, cot_id, cid)
        if not cot:
            abort(404)                                     # ajena o inexistente: misma respuesta
        versiones = mr.versiones_cotizacion(g.db, cot["numero"], cid)
        nueva = next((v for v in versiones if v["version"] > cot["version"] and v["estado"] == "VIGENTE"), None)
        pedido_id = mr.pedido_de_cotizacion(g.db, cot_id, cid)
        pedido = mr.obtener_pedido(g.db, pedido_id, cid) if pedido_id else None
        cot["estimacion_entrega"] = mr.estimacion_entrega(
            g.db, "PEDIDO", pedido_id, cid) if pedido_id else None
        if cot["estimacion_entrega"] is None:
            cot["estimacion_entrega"] = mr.estimacion_entrega(g.db, "COTIZACION", cot_id, cid)
        return render_template("cliente_cotizacion.html", c=cot, versiones=versiones, nueva=nueva,
                               pedido_id=pedido_id, pedido=pedido,
                               entregas=mr.entregas_pendientes(g.db, cid, cot_id) if config.CONFIRMAR_ENTREGA_OC else (),
                               productos=mr.listar_catalogo(g.db))

    @app.post("/cliente/cotizaciones/<int:cot_id>/entregas/<int:entrega_id>/confirmar")
    @requiere_rol("cliente")
    def cliente_confirmar_entrega(cot_id, entrega_id):
        if not config.CONFIRMAR_ENTREGA_OC:
            abort(404)
        volver = url_for("cliente_cotizacion", cot_id=cot_id, _anchor="confirmar-entrega")
        if request.form.get("confirmar_entrega") != "si":
            flash(mr.MENSAJES_ENTREGA["ENTREGA_POR_CONFIRMAR"], "error")
            return redirect(volver)
        resultado = mr.confirmar_entrega_oc(
            g.db, g.usuario["cliente_id"], entrega_id, cot_id, request.form.get("revision", type=int),
            mr.entrega_desde_formulario(request.form), inventario=app.extensions["inventario"])
        if resultado["ok"]:
            texto = f"Datos confirmados. Se generó el pedido {resultado['codigo']}."
            if resultado["estado"] == "ALTERNATIVA_PENDIENTE":
                texto += " Comercial revisará la disponibilidad antes de comprometer la entrega."
            flash(texto, "ok")
            return redirect(url_for("cliente_pedido", ped_id=resultado["pedido_id"]))
        motivo = resultado["motivo"]
        if motivo == "ENTREGA_NO_ENCONTRADA":
            abort(404)
        if motivo == "ENTREGA_YA_CONFIRMADA":
            flash(mr.MENSAJES_ENTREGA[motivo], "atencion")
            return redirect(url_for("cliente_pedido", ped_id=resultado["pedido_id"]))
        flash(mr.MENSAJES_ENTREGA.get(motivo, "La OC requiere revisión en Comercial antes de generar el pedido."), "error")
        if motivo == "ENTREGA_ACTUALIZADA":
            volver = url_for("cliente_cotizacion", cot_id=resultado["cotizacion_id"], _anchor="confirmar-entrega")
        return redirect(volver)

    @app.post("/cliente/cotizaciones/<int:cot_id>/editar")
    @requiere_rol("cliente")
    def cliente_editar_cotizacion(cot_id):
        cid = g.usuario["cliente_id"]
        actual = mr.obtener_cotizacion(g.db, cot_id, cid)
        if not actual:
            abort(404)
        items = []
        skus = request.form.getlist("sku")
        cantidades = request.form.getlist("cantidad")
        for sku, cantidad in zip(skus[:8], cantidades[:8]):
            if not sku.strip():
                continue
            try:
                items.append({"sku": sku.strip(), "cantidad": int(cantidad)})
            except (TypeError, ValueError):
                flash("Indica una cantidad entera para cada producto seleccionado.", "error")
                return redirect(url_for("cliente_cotizacion", cot_id=cot_id))
        r = mr.editar_cotizacion(g.db, cid, cot_id, items)
        if not r.get("ok"):
            flash("No se pudo actualizar la cotización. Revisa que esté vigente, sin pedido asociado y que tenga líneas válidas.", "error")
            return redirect(url_for("cliente_cotizacion", cot_id=cot_id))
        flash(f"Se creó la versión {r['codigo']} de tu cotización.", "ok")
        return redirect(url_for("cliente_cotizacion", cot_id=r["cotizacion_id"]))

    @app.get("/cliente/pedidos")
    @requiere_rol("cliente")
    def cliente_pedidos():
        cid = g.usuario["cliente_id"]
        estado = request.args.get("estado", "")
        estados_validos = ("EN_VALIDACION", "ACEPTADO", "ALTERNATIVA_PENDIENTE", "ALTERNATIVA_PROPUESTA",
                           "ACEPTADO_PARCIAL", "RECHAZADO", "CANCELADO", "HISTORIAL")
        estado = estado if estado in estados_validos else ""
        q = request.args.get("q", "").strip()[:60]
        pedidos = mr.listar_pedidos(g.db, cid, estado=estado or None, q=q or None)
        for pedido in pedidos:
            pedido["estimacion_entrega"] = mr.estimacion_entrega(
                g.db, "PEDIDO", pedido["pedido_id"], cid)
            pedido["logistica"] = actualizar_logistica_pedido(pedido, f"cliente:{cid}")
        hay_pedidos = g.db.execute("SELECT 1 FROM pedidos WHERE cliente_id=? LIMIT 1", (cid,)).fetchone() is not None
        estados = (("EN_VALIDACION", "En validación"), ("ALTERNATIVA_PENDIENTE", "Pendiente por disponibilidad"),
                   ("ALTERNATIVA_PROPUESTA", "Alternativa por responder"), ("ACEPTADO_PARCIAL", "Aceptado parcialmente"),
                   ("ACEPTADO", "Aceptado"), ("RECHAZADO", "Rechazado"), ("CANCELADO", "Cancelado"),
                   ("HISTORIAL", "Historial: aceptados, rechazados y cancelados"))
        return render_template("cliente_pedidos.html", pedidos=pedidos, estado=estado, estados=estados,
                               q=q, hay_pedidos=hay_pedidos,
                               entregas=mr.entregas_pendientes(g.db, cid) if config.CONFIRMAR_ENTREGA_OC else ())

    @app.get("/cliente/notificaciones")
    @requiere_rol("cliente")
    def cliente_notificaciones():
        cid = g.usuario["cliente_id"]
        return render_template("cliente_notificaciones.html", filas=notificaciones.listar(g.db, cid),
                               no_leidas=notificaciones.no_leidas(g.db, cid))

    @app.post("/cliente/notificaciones/marcar-leidas")
    @requiere_rol("cliente")
    def cliente_notificaciones_marcar_leidas():
        notificaciones.marcar_todas_leidas(g.db, g.usuario["cliente_id"])
        flash("Notificaciones marcadas como leídas.", "ok")
        return redirect(url_for("cliente_notificaciones"))

    @app.post("/cliente/notificaciones/<int:notif_id>/abrir")
    @requiere_rol("cliente")
    def cliente_notificacion_abrir(notif_id):
        fila = notificaciones.marcar_leida(g.db, g.usuario["cliente_id"], notif_id)
        if not fila:
            abort(404)
        if fila["pedido_id"]:
            return redirect(url_for("cliente_pedido", ped_id=fila["pedido_id"]))
        if fila["cotizacion_id"]:
            return redirect(url_for("cliente_cotizacion", cot_id=fila["cotizacion_id"]))
        if fila["tipo"] == "ASESOR_MENSAJE":
            return redirect(url_for("cliente_chat") + "#chat-cliente-asesor")
        return redirect(url_for("cliente_notificaciones"))

    @app.get("/notificaciones-internas")
    @requiere_roles("asesor", "supervisor")
    def notificaciones_internas_lista():
        return render_template("notificaciones_internas.html",
                               filas=notificaciones_internas.listar(g.db, g.usuario["id"]))

    @app.post("/notificaciones-internas/marcar-leidas")
    @requiere_roles("asesor", "supervisor")
    def notificaciones_internas_marcar_leidas():
        notificaciones_internas.marcar_todas_leidas(g.db, g.usuario["id"])
        flash("Avisos internos marcados como leídos.", "ok")
        return redirect(url_for("notificaciones_internas_lista"))

    @app.post("/notificaciones-internas/<int:notif_id>/abrir")
    @requiere_roles("asesor", "supervisor")
    def notificaciones_internas_abrir(notif_id):
        fila = notificaciones_internas.marcar_leida(g.db, g.usuario["id"], notif_id)
        if not fila:
            abort(404)
        rol = g.usuario["rol"]
        if fila["tipo"] == "MENSAJE_CLIENTE" and rol == "asesor" and fila["cliente_id"]:
            return redirect(url_for("asesor_mensaje_hilo", cliente_id=fila["cliente_id"]))
        if fila["objeto_tipo"] == "escalamiento" and rol == "supervisor":
            return redirect(url_for("trab_escalamiento", esc_id=fila["objeto_id"]))
        if fila["objeto_tipo"] == "reposicion" and rol == "supervisor":
            return redirect(url_for("trab_stock") + "#solicitudes-reposicion")
        if fila["objeto_tipo"] == "pedido":
            pedido = g.db.execute("SELECT cliente_id FROM pedidos WHERE id=? AND cliente_id=?",
                                   (fila["objeto_id"], fila["cliente_id"])).fetchone()
            if not pedido:
                abort(404)
            if rol == "asesor":
                return redirect(url_for("asesor_documentos_cliente", cliente_id=pedido["cliente_id"],
                                        _anchor=f"pedido-{fila['objeto_id']}"))
            return redirect(url_for("trab_pedido", ped_id=fila["objeto_id"]))
        if fila["cliente_id"]:
            if rol == "asesor":
                return redirect(url_for("asesor_atender_cliente", cliente_id=fila["cliente_id"]))
            return redirect(url_for("trab_contacto", cli_id=fila["cliente_id"]))
        return redirect(url_for("notificaciones_internas_lista"))

    @app.get("/cliente/pedidos/<int:ped_id>")
    @requiere_rol("cliente")
    def cliente_pedido(ped_id):
        ped = mr.obtener_pedido(g.db, ped_id, g.usuario["cliente_id"])
        if not ped:
            abort(404)
        ped["logistica"] = actualizar_logistica_pedido(ped, f"cliente:{g.usuario['cliente_id']}")
        ped["estimacion_entrega"] = mr.estimacion_entrega(
            g.db, "PEDIDO", ped["pedido_id"], g.usuario["cliente_id"])
        return render_template("cliente_pedido.html", p=ped, puede_cancelar=mr.puede_cancelar_pedido(ped),
                               plazo_cancelacion=config.CANCELACION_OC_PLAZO_HORAS)

    @app.post("/cliente/pedidos/<int:ped_id>/alternativa")
    @requiere_rol("cliente")
    def cliente_responder_alternativa(ped_id):
        cid = g.usuario["cliente_id"]
        if not mr.obtener_pedido(g.db, ped_id, cid):
            abort(404)
        decision = request.form.get("decision")
        if decision not in ("aceptar", "rechazar", "otra", "seguir", "cancelar"):
            abort(400)
        if decision in ("aceptar", "rechazar"):
            r = mr.responder_alternativa(g.db, cid, ped_id, decision == "aceptar",
                                         inventario=app.extensions["inventario"])
        elif decision == "otra":
            r = mr.solicitar_otra_alternativa(g.db, cid, ped_id, inventario=app.extensions["inventario"])
        elif decision == "seguir":
            r = mr.continuar_pedido_en_espera(g.db, cid, ped_id)
        else:
            r = mr.cancelar_pedido(g.db, cid, ped_id)
        if r["ok"]:
            mensajes = {"aceptar": "Tu aceptación quedó registrada. SEGCAL coordinará contigo la atención del pedido.",
                        "rechazar": "Registré que no aceptas esta alternativa. Elige si quieres revisar otra propuesta, mantener la OC en espera o cancelarla.",
                        "otra": "Registré tu solicitud. SEGCAL revisará la otra alternativa y te responderá sin comprometer una fecha.",
                        "seguir": "Tu OC sigue activa y queda en espera de reposición. No hay una fecha confirmada.",
                        "cancelar": "La orden de compra quedó cancelada."}
            flash(mensajes[decision], "ok")
        elif r["motivo"] == "STOCK_CAMBIO":
            flash("No fue posible confirmar la propuesta mientras decidías. SEGCAL revisará tu pedido nuevamente.", "error")
        elif r["motivo"] == "CANCELACION_DESHABILITADA":
            flash("La cancelación de pedidos está desactivada.", "error")
        elif r["motivo"] == "PLAZO_CANCELACION_VENCIDO":
            flash("Venció el plazo habilitado para cancelar esta orden.", "error")
        else:
            flash("Esta opción ya no está disponible para el estado actual del pedido.", "error")
        return redirect(url_for("cliente_pedido", ped_id=ped_id))

    # ------------------------------------------------------------ vistas iniciales del asesor
    @app.get("/clientes")
    @requiere_roles("asesor", "supervisor")
    def asesor_clientes():
        q = request.args.get("q", "").strip()[:60]
        estado = request.args.get("estado", "ACTIVOS").strip().upper()
        if estado not in ("ACTIVOS", "ARCHIVADOS", "TODOS"):
            estado = "ACTIVOS"
        return render_template("asesor_clientes.html", filas=panel.listar_contactos(g.db, q, estado), q=q,
                               estado=estado)

    @app.post("/clientes")
    @requiere_rol("asesor")
    def asesor_crear_contacto():
        resultado = gestion_contactos.crear(
            g.db, request.form, f"asesor:{g.usuario['id']}", "asesor")
        if resultado.get("ok"):
            flash("Contacto creado. No se generó una cuenta ni una contraseña para el portal.", "ok")
            return redirect(url_for("asesor_atender_cliente", cliente_id=resultado["cliente_id"]))
        if resultado.get("errores"):
            flash(" ".join(resultado["errores"].values()), "error")
        else:
            flash("No se pudo crear el contacto.", "error")
        return redirect(url_for("asesor_clientes"))

    @app.route("/clientes/<int:cliente_id>/editar", methods=["GET", "POST"])
    @requiere_roles("asesor", "supervisor")
    def asesor_editar_contacto(cliente_id):
        cliente = panel.obtener_contacto(g.db, cliente_id)
        if not cliente:
            abort(404)
        if request.method == "POST":
            rol = g.usuario["rol"]
            resultado = gestion_contactos.actualizar_operativos(
                g.db, cliente_id, request.form, f"{rol}:{g.usuario['id']}", rol)
            if resultado.get("ok"):
                flash("Datos de contacto actualizados.", "ok")
                if rol == "supervisor":
                    return redirect(url_for("trab_contacto", cli_id=cliente_id))
                return redirect(url_for("asesor_atender_cliente", cliente_id=cliente_id))
            if resultado.get("errores"):
                flash(" ".join(resultado["errores"].values()), "error")
                for campo in ("representante", "telefono", "direccion"):
                    cliente[campo] = request.form.get(campo, "")[:200]
                cliente["email"] = request.form.get("correo", cliente["email"])[:120]
            else:
                flash("No se pudo actualizar el contacto.", "error")
        return render_template("asesor_contacto_editar.html", cliente=cliente)

    @app.post("/clientes/<int:cliente_id>/archivo")
    @requiere_roles("asesor", "supervisor")
    def cambiar_archivo_contacto(cliente_id):
        accion = request.form.get("accion", "").strip().lower()
        if accion not in ("archivar", "restaurar"):
            abort(400)
        resultado = gestion_contactos.cambiar_archivado(
            g.db, cliente_id, accion == "archivar", f"{g.usuario['rol']}:{g.usuario['id']}", g.usuario["rol"])
        if resultado.get("ok"):
            flash("Contacto archivado; su historial se conservó." if accion == "archivar"
                  else "Contacto restaurado al directorio activo.", "ok")
        elif resultado.get("motivo") == "NO_ENCONTRADO":
            abort(404)
        else:
            flash("No se pudo cambiar el estado del contacto.", "error")
        estado = "ARCHIVADOS" if accion == "archivar" else "ACTIVOS"
        return redirect(url_for("asesor_clientes", estado=estado))

    def _render_copiloto_cliente(cliente_id):
        cliente = panel.obtener_contacto(g.db, cliente_id)
        if not cliente:
            abort(404)
        chat_reglas.iniciar(g.db, cliente_id, asesor_id=g.usuario["id"])
        tiene_portal = bool(flujo_clientes_activo() and chat_cliente_asesor.cliente_con_portal(g.db, cliente_id))
        return render_template("asesor_atencion.html", cliente=cliente,
                               chat_mensajes=chat_reglas.historial(g.db, cliente_id, asesor_id=g.usuario["id"]),
                               chat_op=chat_reglas.opciones(g.db, cliente_id, asesor_id=g.usuario["id"]),
                               tiene_portal=tiene_portal)

    def _render_documentos_cliente(cliente_id, finanzas=None):
        cliente = panel.obtener_contacto(g.db, cliente_id)
        if not cliente:
            abort(404)
        productos = [dict(r) for r in g.db.execute(
            "SELECT sku,codigo_fuente,descripcion,categoria,talla,unidad FROM productos "
            "WHERE activo=1 ORDER BY categoria,descripcion,talla").fetchall()]
        cotizaciones = mr.listar_cotizaciones(g.db, cliente_id)
        for cot in cotizaciones:
            cot["pedido_id"] = mr.pedido_de_cotizacion(g.db, cot["cotizacion_id"], cliente_id)
            cot["versiones"] = mr.versiones_cotizacion(g.db, cot["numero"], cliente_id)
            cot["estimacion_entrega"] = mr.estimacion_entrega(
                g.db, "COTIZACION", cot["cotizacion_id"], cliente_id)
            cot["historial_entrega"] = mr.historial_estimaciones_entrega(
                g.db, "COTIZACION", cot["cotizacion_id"], cliente_id)
        pedidos = mr.listar_pedidos(g.db, cliente_id)
        for pedido in pedidos:
            pedido["estimacion_entrega"] = mr.estimacion_entrega(
                g.db, "PEDIDO", pedido["pedido_id"], cliente_id)
            pedido["historial_entrega"] = mr.historial_estimaciones_entrega(
                g.db, "PEDIDO", pedido["pedido_id"], cliente_id)
            if pedido["estado"] in ("ACEPTADO", "ACEPTADO_PARCIAL"):
                telefono = re.sub(r"[\s()+-]", "", cliente["telefono"] or "")
                if re.fullmatch(r"9\d{8}", telefono):
                    telefono = "51" + telefono
                if re.fullmatch(r"[1-9]\d{9,14}", telefono):
                    mensaje = f"Hola. Te compartimos la referencia de tu pedido SEGCAL {pedido['codigo']}."
                    pedido["whatsapp"] = f"https://wa.me/{telefono}?{urlencode({'text': mensaje})}"
                pedido["logistica"] = actualizar_logistica_pedido(pedido, f"asesor:{g.usuario['id']}")
                pedido["historial_entrega"] = mr.historial_estimaciones_entrega(
                    g.db, "PEDIDO", pedido["pedido_id"], cliente_id)
        pedidos_por_id = {p["pedido_id"]: p for p in pedidos}
        for cot in cotizaciones:
            if cot["pedido_id"]:
                cot["pedido_codigo"] = pedidos_por_id.get(cot["pedido_id"], {}).get("codigo", f"PED-{cot['pedido_id']:04d}")
        return render_template("asesor_documentos_cliente.html", cliente=cliente, productos=productos,
                               cotizaciones=cotizaciones, pedidos=pedidos, finanzas=finanzas,
                               correo_cotizacion=correo_cotizaciones.destinatario(cliente) if enviador_correo.habilitado else "",
                               entregas=mr.entregas_pendientes(g.db, cliente_id) if config.CONFIRMAR_ENTREGA_OC else (),
                               archivos_pdf=documentos_pdf.listar(g.db, cliente_id))

    @app.get("/copiloto")
    @requiere_rol("asesor")
    def asesor_copiloto():
        if request.args.get("q"):
            return redirect(url_for("asesor_gestion_manual", q=request.args["q"][:60]))
        return render_template("asesor_copiloto.html")

    @app.get("/copiloto/manual")
    @requiere_rol("asesor")
    def asesor_gestion_manual():
        q = request.args.get("q", "").strip()[:60]
        return render_template("asesor_gestion_manual.html", filas=panel.listar_contactos(g.db, q), q=q)

    @app.route("/equipo/asistente", methods=["GET", "POST"])
    @requiere_roles("asesor", "supervisor")
    def asistente_equipo():
        supervisor = g.usuario["rol"] == "supervisor"
        rol = "Supervisor" if supervisor else "Asesor"
        if supervisor:
            opciones = {
                "escalamientos": ("Escalamientos", "trab_escalamientos", "Revisa el motivo y la evidencia. Si la OC trae "
                                  "un precio anterior, registra la OC corregida contra la versión vigente y pide al cliente "
                                  "que confirme los datos de entrega."),
                "pedidos": ("Pedidos", "trab_pedidos", "Consulta el folio PED y su vínculo con la OC y la cotización."),
                "cotizaciones": ("Cotizaciones", "trab_cotizaciones", "Abre la cotización y revisa qué versión está vigente."),
            }
        else:
            opciones = {
                "clientes": ("Atender cliente", "asesor_chat_selector", "Identifica al cliente para abrir su expediente, "
                             "preparar una cotización o registrar una OC."),
                "pedidos": ("Pedidos", "asesor_pedidos", "Revisa los datos de entrega. El cliente debe confirmar quién recibe, "
                            "dirección, fecha y horario antes de que se genere el pedido."),
                "cotizaciones": ("Cotizaciones", "asesor_cotizaciones", "Comprueba la versión vigente antes de aceptar una OC. "
                                 "Si el precio difiere, deriva el escalamiento al supervisor."),
            } if flujo_asesor_activo() else {
                "mensajes": ("Mensajes", "asesor_mensajes", "Abre Mensajes de clientes para revisar y responder sus consultas."),
            }
        tema = request.form.get("tema")
        pregunta = request.form.get("pregunta", "").strip()
        if len(pregunta) > 600 or (tema and tema not in opciones):
            abort(400)
        datos = {"guia_del_perfil": [op[2] for op in opciones.values()]}
        if supervisor or flujo_asesor_activo():
            datos["pedidos_por_estado"] = dict(g.db.execute(
                "SELECT estado,COUNT(*) FROM pedidos GROUP BY estado"
            ).fetchall())
            datos["cotizaciones_vigentes"] = g.db.execute(
                "SELECT COUNT(*) FROM cotizaciones WHERE estado='VIGENTE'"
            ).fetchone()[0]
            if supervisor:
                datos["escalamientos_abiertos"] = g.db.execute(
                    "SELECT COUNT(*) FROM escalamientos WHERE estado='ABIERTO'"
                ).fetchone()[0]
            folio = re.search(r"\bPED-[0-9]{1,12}\b", pregunta.upper())
            if folio:
                fila = g.db.execute("""
                    SELECT p.codigo,p.oc_ref,p.estado,c.numero AS cotizacion,c.version
                    FROM pedidos p JOIN cotizaciones c ON c.id=p.cotizacion_id WHERE p.codigo=?
                """, (folio.group(),)).fetchone()
                datos["pedido_consultado"] = dict(fila) if fila else {"codigo": folio.group(), "encontrado": False}
        respuesta = opciones[tema][2] if tema else ""
        aviso = ""
        if pregunta and not tema:
            if supervisor or flujo_asesor_activo():
                respuesta = consultas_chat.responder(g.db, pregunta, rol=rol.lower()) or ""
            if not respuesta:
                try:
                    from sie_documentos import ErrorOpenAI, responder_asistente

                    respuesta = responder_asistente(f"Comercial, perfil {rol}", pregunta, datos,
                                                     config.OPENAI_API_KEY, config.OPENAI_CHAT_MODEL)
                except ImportError:
                    aviso = "La integración con OpenAI no está disponible."
                except ErrorOpenAI as exc:
                    aviso = str(exc)
            if aviso:
                respuesta = ("Para comprobar un dato, indica el folio COT, PED o ESC. Los atajos abren "
                             "la pantalla donde puedes revisar la información de tu perfil.")
        return render_template("asistente_equipo.html", rol=rol, opciones=opciones, datos=datos,
                               tema=tema, pregunta=pregunta, respuesta=respuesta, aviso=aviso)

    @app.get("/copiloto/chat")
    @requiere_rol("asesor")
    def asesor_chat_selector():
        chat_selector_asesor.iniciar(g.db, g.usuario["id"])
        return render_template("asesor_chat_global.html",
                               mensajes=chat_selector_asesor.historial(g.db, g.usuario["id"]),
                               op=chat_selector_asesor.opciones(g.db, g.usuario["id"]))

    @app.post("/copiloto/chat")
    @requiere_rol("asesor")
    def asesor_chat_selector_enviar():
        resultado = chat_selector_asesor.procesar(g.db, g.usuario["id"],
            accion=request.form.get("accion", ""), texto=request.form.get("texto", ""), orientador=orientar_consulta)
        if resultado.get("abrir_cliente_id"):
            return redirect(url_for("asesor_atender_cliente", cliente_id=resultado["abrir_cliente_id"], _anchor="chat-asesor"))
        return redirect(url_for("asesor_chat_selector") + "#ultimo")

    @app.post("/copiloto/chat/reiniciar")
    @requiere_rol("asesor")
    def asesor_chat_selector_reiniciar():
        chat_selector_asesor.reiniciar(g.db, g.usuario["id"])
        return redirect(url_for("asesor_chat_selector") + "#ultimo")

    @app.get("/copiloto/catalogo")
    @requiere_rol("asesor")
    def asesor_catalogo():
        q = request.args.get("q", "").strip()[:60]
        cat = request.args.get("categoria", "").strip()[:60]
        talla = request.args.get("talla", "").strip()[:40]
        unidad = request.args.get("unidad", "").strip()[:30]
        stock_logistico = stock_logistico_catalogo(refrescar=request.args.get("actualizar_stock") == "1")
        filas = adjuntar_stock_logistico(
            mr.listar_catalogo(g.db, q or None, cat or None, talla or None, unidad or None), stock_logistico)
        categorias = [r["categoria"] for r in g.db.execute("SELECT DISTINCT categoria FROM productos WHERE activo=1 ORDER BY categoria")]
        tallas = [r["talla"] for r in g.db.execute("SELECT DISTINCT talla FROM productos WHERE activo=1 ORDER BY talla")]
        unidades = [r["unidad"] for r in g.db.execute("SELECT DISTINCT unidad FROM productos WHERE activo=1 ORDER BY unidad")]
        productos_reposicion = [dict(r) for r in g.db.execute(
            "SELECT sku,descripcion,talla FROM productos WHERE activo=1 ORDER BY descripcion,talla,sku").fetchall()]
        mis_reposiciones = panel.solicitudes_reposicion(g.db, solicitada_por=g.usuario["id"])
        return render_template("asesor_catalogo.html", filas=filas, categorias=categorias, tallas=tallas,
                               unidades=unidades, q=q, categoria=cat, talla=talla, unidad=unidad,
                               productos_reposicion=productos_reposicion, mis_reposiciones=mis_reposiciones,
                               comercial_reposicion_habilitada=app.config["COMERCIAL_REPOSICION_HABILITADA"],
                               logistica_conectada=cliente_logistica.habilitado,
                               logistica_cache_segundos=cliente_logistica.cache_segundos)

    @app.post("/copiloto/reposiciones")
    @requiere_rol("asesor")
    def asesor_solicitar_reposicion():
        if not app.config["COMERCIAL_REPOSICION_HABILITADA"]:
            flash("Las solicitudes de reposición desde Comercial están desactivadas en la configuración.", "atencion")
            return redirect(url_for("asesor_catalogo"))
        r = mr.solicitar_reposicion(g.db, g.usuario["id"], request.form.get("sku", ""),
                                    _entero(request.form.get("cantidad")), request.form.get("motivo", ""))
        if r["ok"]:
            flash(f"Solicitud {r['codigo']} enviada a Gerencia para revisión. No se modificó el inventario ni se envió a Logística.", "ok")
        elif r["motivo"] == "CANTIDAD_INVALIDA":
            flash("Ingresa una cantidad entera mayor que cero para solicitar la reposición.", "error")
        elif r["motivo"] == "PRODUCTO_NO_ENCONTRADO":
            flash("Ese producto no existe o está inactivo.", "error")
        else:
            flash(MENSAJES["NO_AUTORIZADO"], "error")
        return redirect(url_for("asesor_catalogo") + "#solicitudes-reposicion")

    @app.get("/copiloto/cotizaciones")
    @requiere_rol("asesor")
    def asesor_cotizaciones():
        estado = request.args.get("estado", "")
        estados = ("VIGENTE", "VENCIDA", "SUPERSEDIDA", "CONVERTIDA", "EXPIRADA")
        estado = estado if estado in estados else ""
        q = request.args.get("q", "").strip()[:60]
        solo_ultima = request.args.get("versiones", "") == "ultima"
        filas = panel.listar_cotizaciones_todas(g.db, estado or None, q or None, solo_ultima)
        return render_template("asesor_cotizaciones.html", filas=filas, estado=estado, estados=estados,
                               q=q, solo_ultima=solo_ultima)

    @app.get("/copiloto/pedidos")
    @requiere_rol("asesor")
    def asesor_pedidos():
        estado = request.args.get("estado", "")
        estados = ("ACTIVOS", "ESPERA_REPOSICION", "ALTERNATIVA_PROPUESTA", "ACEPTADO_PARCIAL",
                   "ACEPTADO", "RECHAZADO", "CANCELADO")
        estado = estado if estado in estados else ""
        q = request.args.get("q", "").strip()[:60]
        filas = panel.listar_pedidos_todos(g.db, estado or None, q or None)
        for pedido in filas:
            pedido["estimacion_entrega"] = mr.estimacion_entrega(
                g.db, "PEDIDO", pedido["id"], pedido["cliente_id"])
            if pedido["estado"] not in ("ACEPTADO", "ACEPTADO_PARCIAL"):
                continue
            pedido["logistica"] = actualizar_logistica_pedido(pedido, f"asesor:{g.usuario['id']}")
        return render_template("asesor_pedidos.html", filas=filas, estado=estado, estados=estados, q=q)

    @app.get("/copiloto/clientes/<int:cliente_id>")
    @requiere_rol("asesor")
    def asesor_atender_cliente(cliente_id):
        return _render_copiloto_cliente(cliente_id)

    @app.get("/copiloto/clientes/<int:cliente_id>/documentos")
    @requiere_rol("asesor")
    def asesor_documentos_cliente(cliente_id):
        return _render_documentos_cliente(cliente_id)

    @app.post("/copiloto/clientes/<int:cliente_id>/entrega-estimada")
    @requiere_rol("asesor")
    def asesor_actualizar_entrega_estimada(cliente_id):
        tipo = request.form.get("tipo_objeto", "").strip().upper()
        objeto_id = _entero(request.form.get("objeto_id", ""))
        resultado = mr.registrar_estimacion_entrega(
            g.db, cliente_id, tipo, objeto_id, request.form.get("fecha_desde", ""),
            request.form.get("fecha_hasta", ""), request.form.get("motivo", ""),
            g.usuario["id"], "asesor")
        ancla = f"cotizacion-{objeto_id}" if tipo == "COTIZACION" else f"pedido-{objeto_id}"
        if resultado.get("ok"):
            flash("Ventana estimada actualizada. Quedaron registrados el motivo y el historial del cambio.", "ok")
        else:
            mensajes = {
                "NO_AUTORIZADO": "No tienes permiso para registrar fechas estimadas.",
                "MOTIVO_REQUERIDO": "Explica el motivo del plazo estimado (al menos 5 caracteres).",
                "FECHAS_INVALIDAS": "Ingresa una fecha válida para el inicio y el fin de la ventana.",
                "FECHA_ANTERIOR": "La fecha estimada no puede estar en el pasado.",
                "RANGO_INVALIDO": "La fecha final debe ser igual o posterior a la inicial.",
                "COTIZACION_NO_EDITABLE": "Solo se puede estimar la entrega de una cotización vigente que aún no tenga pedido.",
                "PEDIDO_NO_EDITABLE": "Solo se puede actualizar la entrega de pedidos aceptados o aceptados parcialmente.",
                "OBJETO_NO_ENCONTRADO": "No encontré ese documento para este cliente.",
            }
            flash(mensajes.get(resultado.get("motivo"), "No se pudo registrar la ventana estimada."), "error")
        return redirect(url_for("asesor_documentos_cliente", cliente_id=cliente_id) + f"#{ancla}")

    @app.get("/copiloto/mensajes")
    @requiere_rol("asesor")
    def asesor_mensajes():
        if not flujo_clientes_activo():
            return render_template("asesor_mensajes.html", hilos=[], q="", desactivado=True)
        q = request.args.get("q", "").strip()[:60]
        return render_template("asesor_mensajes.html", hilos=chat_cliente_asesor.hilos_asesor(g.db, q),
                               q=q, desactivado=False)

    @app.post("/copiloto/clientes/<int:cliente_id>/mensajes")
    @app.route("/copiloto/mensajes/<int:cliente_id>", methods=["GET", "POST"])
    @requiere_rol("asesor")
    def asesor_mensaje_hilo(cliente_id):
        if not flujo_clientes_activo():
            abort(404)
        cliente = chat_cliente_asesor.cliente_con_portal(g.db, cliente_id)
        if not cliente:
            abort(404)
        if request.method == "POST":
            with transaccion(g.db):
                resultado = chat_cliente_asesor.enviar(
                    g.db, cliente_id, g.usuario["id"], "asesor", request.form.get("texto", ""))
                if resultado.get("ok"):
                    notificaciones.crear(
                        g.db, cliente_id, "ASESOR_MENSAJE", "Respuesta del asesor",
                        "Tienes una respuesta del equipo comercial.", resultado["fecha"])
            if not resultado.get("ok"):
                flash("No se pudo enviar la respuesta. Revisa el contenido y el límite de 1000 caracteres.", "error")
            else:
                return redirect(url_for("asesor_mensaje_hilo", cliente_id=cliente_id) + "#mensajes")
        mensajes = chat_cliente_asesor.historial(g.db, cliente_id)
        chat_cliente_asesor.marcar_leidos(g.db, cliente_id, "asesor")
        g.db.execute("UPDATE notificaciones_internas SET leida=1 WHERE usuario_id=? AND cliente_id=? "
                     "AND tipo='MENSAJE_CLIENTE' AND leida=0", (g.usuario["id"], cliente_id))
        return render_template("asesor_mensaje_hilo.html", cliente=cliente, mensajes=mensajes,
                               max_texto=chat_cliente_asesor.MAX_TEXTO)

    @app.post("/copiloto/clientes/<int:cliente_id>/chat")
    @requiere_rol("asesor")
    def asesor_chat_enviar(cliente_id):
        if not panel.obtener_contacto(g.db, cliente_id):
            abort(404)
        chat_reglas.procesar(
            g.db, cliente_id, accion=request.form.get("accion", ""),
            texto=request.form.get("texto", ""), form=request.form, asesor_id=g.usuario["id"],
            inventario=app.extensions["inventario"], orientador=orientar_consulta,
        )
        return redirect(url_for("asesor_atender_cliente", cliente_id=cliente_id, _anchor="chat-asesor"))

    @app.post("/copiloto/clientes/<int:cliente_id>/documentos")
    @requiere_rol("asesor")
    def asesor_cargar_documento(cliente_id):
        if not panel.obtener_contacto(g.db, cliente_id):
            abort(404)
        guardar_pdf_desde_formulario(cliente_id, f"asesor:{g.usuario['id']}", "asesor", g.usuario["id"])
        return redirect(url_for("asesor_documentos_cliente", cliente_id=cliente_id, _anchor="documentos-pdf"))

    @app.post("/copiloto/clientes/<int:cliente_id>/cotizacion-pdf")
    @requiere_rol("asesor")
    def asesor_cotizacion_pdf(cliente_id):
        if not panel.obtener_contacto(g.db, cliente_id):
            abort(404)
        registrar_cotizacion_pdf_desde_formulario(cliente_id, f"asesor:{g.usuario['id']}", "asesor", g.usuario["id"])
        return redirect(url_for("asesor_documentos_cliente", cliente_id=cliente_id, _anchor="documentos-pdf"))

    @app.post("/copiloto/clientes/<int:cliente_id>/oc-pdf")
    @requiere_rol("asesor")
    def asesor_oc_pdf(cliente_id):
        if not panel.obtener_contacto(g.db, cliente_id):
            abort(404)
        registrar_oc_pdf_desde_formulario(cliente_id, f"asesor:{g.usuario['id']}", "asesor", g.usuario["id"])
        return redirect(url_for("asesor_documentos_cliente", cliente_id=cliente_id, _anchor="documentos-pdf"))

    @app.post("/copiloto/clientes/<int:cliente_id>/chat/reiniciar")
    @requiere_rol("asesor")
    def asesor_chat_reiniciar(cliente_id):
        if not panel.obtener_contacto(g.db, cliente_id):
            abort(404)
        chat_reglas.reiniciar(g.db, cliente_id, asesor_id=g.usuario["id"])
        return redirect(url_for("asesor_atender_cliente", cliente_id=cliente_id, _anchor="chat-asesor"))

    @app.post("/copiloto/clientes/<int:cliente_id>/finanzas")
    @requiere_rol("asesor")
    def asesor_consultar_finanzas(cliente_id):
        c = panel.obtener_contacto(g.db, cliente_id)
        if not c:
            abort(404)
        resultado = agentes_integrados.finanzas(cliente_id, c.get("email", ""))
        registrar_senal_financiera(cliente_id, resultado, f"asesor:{g.usuario['id']}")
        return _render_documentos_cliente(cliente_id, finanzas=resultado)

    @app.post("/copiloto/clientes/<int:cliente_id>/cotizaciones/<int:cot_id>/editar")
    @requiere_rol("asesor")
    def asesor_editar_cotizacion(cliente_id, cot_id):
        cot = mr.obtener_cotizacion(g.db, cot_id, cliente_id)
        if not cot:
            abort(404)
        pedido_id = mr.pedido_de_cotizacion(g.db, cot_id, cliente_id)
        if pedido_id:
            flash(f"La cotización ya está vinculada al pedido PED-{pedido_id:04d}; no se modifica. Revisa el pedido asociado.", "atencion")
            return redirect(url_for("asesor_documentos_cliente", cliente_id=cliente_id, _anchor=f"pedido-{pedido_id}"))
        skus, cantidades = request.form.getlist("sku"), request.form.getlist("cantidad")
        if len(skus) != len(cantidades) or len(skus) > 8:
            flash("No se pudo leer el detalle. La cotización admite hasta 8 líneas.", "error")
            return redirect(url_for("asesor_documentos_cliente", cliente_id=cliente_id, _anchor=f"cotizacion-{cot_id}"))
        items = []
        for sku_raw, cantidad_raw in zip(skus, cantidades):
            sku, cantidad_txt = sku_raw.strip().upper()[:80], cantidad_raw.strip()
            if not sku and not cantidad_txt:
                continue
            cantidad = _entero(cantidad_txt)
            if not sku or cantidad is None or cantidad <= 0:
                flash("Completa cada línea con producto y cantidad entera mayor que cero.", "error")
                return redirect(url_for("asesor_documentos_cliente", cliente_id=cliente_id, _anchor=f"cotizacion-{cot_id}"))
            items.append({"sku": sku, "cantidad": cantidad})
        resultado = mr.editar_cotizacion(g.db, cliente_id, cot_id, items, actor=f"asesor:{g.usuario['id']}")
        if resultado.get("ok"):
            flash(f"Se creó la versión {resultado['codigo']} de la cotización.", "ok")
            return redirect(url_for("asesor_documentos_cliente", cliente_id=cliente_id,
                                    _anchor=f"cotizacion-{resultado['cotizacion_id']}"))
        flash("No se pudo editar: verifica que la cotización esté vigente, sin OC asociada y con líneas válidas.", "error")
        return redirect(url_for("asesor_documentos_cliente", cliente_id=cliente_id, _anchor=f"cotizacion-{cot_id}"))

    @app.post("/copiloto/clientes/<int:cliente_id>/cotizaciones")
    @requiere_rol("asesor")
    def asesor_crear_cotizacion(cliente_id):
        if not panel.obtener_contacto(g.db, cliente_id):
            abort(404)
        skus = request.form.getlist("sku")
        cantidades = request.form.getlist("cantidad")
        if len(skus) != len(cantidades) or len(skus) > 8:
            flash("No se pudo leer el detalle. Selecciona hasta 8 líneas de producto.", "error")
            return redirect(url_for("asesor_documentos_cliente", cliente_id=cliente_id))
        items = []
        for sku_raw, cantidad_raw in zip(skus, cantidades):
            sku, cantidad_txt = sku_raw.strip().upper()[:80], cantidad_raw.strip()
            if not sku and not cantidad_txt:
                continue
            cantidad = _entero(cantidad_txt)
            if not sku or cantidad is None or cantidad <= 0:
                flash("Completa cada línea con un producto y una cantidad entera mayor que cero.", "error")
                return redirect(url_for("asesor_documentos_cliente", cliente_id=cliente_id))
            items.append({"sku": sku, "cantidad": cantidad})
        if not items:
            flash("Agrega al menos un producto para preparar la cotización.", "error")
            return redirect(url_for("asesor_documentos_cliente", cliente_id=cliente_id))

        resultado = mr.crear_cotizacion(g.db, cliente_id, items, actor=f"asesor:{g.usuario['id']}")
        if resultado.get("ok"):
            flash(f"Cotización {resultado['codigo']} generada por el motor comercial.", "ok")
        elif resultado.get("estado") == "ESCALADO":
            tipo = ETIQUETA_TIPO.get(resultado.get("tipo"), "revisión comercial")
            codigo = f"ESC-{resultado['escalamiento_id']:04d}"
            flash(f"No se emitió la cotización: {tipo.lower()} requiere revisión del supervisor ({codigo}).", "atencion")
        else:
            flash("No se pudo generar la cotización. Revisa los productos y cantidades ingresados.", "error")
        return redirect(url_for("asesor_documentos_cliente", cliente_id=cliente_id))

    @app.post("/copiloto/clientes/<int:cliente_id>/ordenes/revisar-archivo")
    @requiere_rol("asesor")
    def asesor_revisar_archivo_oc(cliente_id):
        cotizacion = mr.obtener_cotizacion(g.db, request.form.get("cotizacion_id", type=int), cliente_id)
        cliente = panel.obtener_contacto(g.db, cliente_id)
        if not cliente or not cotizacion:
            abort(404)
        if cotizacion["estado"] != "VIGENTE":
            flash("Selecciona la cotización vigente antes de importar.", "error")
            return redirect(url_for("asesor_documentos_cliente", cliente_id=cliente_id))
        archivo = request.files.get("archivo")
        avisos = []
        entrega = mr.entrega_desde_formulario(request.form)
        if archivo and archivo.filename:
            try:
                from sie_documentos import MAX_ARCHIVO, leer_documento
                raw, origen = leer_documento("oc", archivo.filename, archivo.stream.read(MAX_ARCHIVO + 1))
                if not 0 < len(raw["items"]) <= 12:
                    raise ValueError("La revisión comercial admite de 1 a 12 líneas por OC.")
                filas = []
                avisos.extend(f"Revisa {campo} en el documento." for campo in raw["campos_dudosos"])
                for item in raw["items"]:
                    codigo = item["id_producto"].strip().upper()
                    mapeadas = [l for l in cotizacion["lineas"] if codigo and
                                codigo in (l["sku"].upper(), (l["codigo_fuente"] or "").upper())]
                    sku = mapeadas[0]["sku"] if len(mapeadas) == 1 else codigo
                    if len(mapeadas) != 1:
                        avisos.append(f"Verifica el código de {item['descripcion'] or codigo or 'la línea sin código'}.")
                    cantidad = _cantidad_oc_importada(item["cantidad"])
                    filas.append({"sku": sku, "cantidad": (cantidad if cantidad is not None else
                                                           "" if item["cantidad"] is None else item["cantidad"]),
                                  "precio": "" if item["precio_unitario"] is None else item["precio_unitario"],
                                  "descripcion": item["descripcion"], "dudosos": item["campos_dudosos"]})
                referencia = raw["numero_oc"]
                entrega["fecha"] = raw.get("fecha_entrega", "")
                ruc = raw["cliente_ruc"]
                pago = ""
                if ruc and cliente["ruc"] and ruc != cliente["ruc"]:
                    avisos.append("El RUC leído difiere del cliente seleccionado.")
            except (ValueError, ImportError) as exc:
                flash(str(exc) if isinstance(exc, ValueError) else "Instala el lector compartido de Integracion SIE.",
                      "error")
                return redirect(url_for("asesor_documentos_cliente", cliente_id=cliente_id))
        else:
            skus = request.form.getlist("sku")
            cantidades = request.form.getlist("cantidad_oc")
            precios = request.form.getlist("precio_oc")
            if not 0 < len(skus) == len(cantidades) == len(precios) <= 12:
                abort(400)
            filas = [{"sku": sku.strip().upper()[:80], "cantidad": cantidad, "precio": precio,
                      "descripcion": "", "dudosos": []} for sku, cantidad, precio in zip(skus, cantidades, precios)]
            referencia, ruc, pago = (request.form.get(k, "") for k in ("oc_ref", "ruc_revisado", "medio_pago"))
            origen = "Datos revisados por el asesor"
        for fila in filas:
            fila["stock"] = mr.consultar_stock(g.db, fila["sku"], app.extensions["inventario"]) if fila["sku"] else None
            cantidad = _cantidad_oc_importada(fila["cantidad"])
            fila["comparacion_stock"] = None
            if cantidad is not None:
                fila["cantidad"] = cantidad
                if fila["stock"] and fila["stock"]["disponible"] is not None:
                    fila["comparacion_stock"] = (
                        "Alcanza" if fila["stock"]["disponible"] >= cantidad else "Stock insuficiente"
                    )
        necesita_revision = (avisos or not referencia or not ruc or any(
            l["dudosos"] or not l["sku"] or l["cantidad"] == "" or l["precio"] == "" for l in filas
            if l["sku"] or l["cantidad"] != "" or l["precio"] != "" or l["dudosos"]
        ))
        if len(filas) < 12 and not any(not (l["sku"] or l["cantidad"] != "" or l["precio"] != "") for l in filas):
            filas.append({"sku": "", "cantidad": "", "precio": "", "descripcion": "", "dudosos": [], "stock": None})
        return render_template("asesor_revisar_oc.html", cliente=cliente, cotizacion=cotizacion, filas=filas,
                               referencia=referencia, ruc=ruc, pago=pago, origen=origen, avisos=avisos,
                               entrega=entrega,
                               confianza="Revisión necesaria" if necesita_revision else "Campos completos")

    @app.post("/copiloto/clientes/<int:cliente_id>/ordenes")
    @requiere_rol("asesor")
    def asesor_registrar_oc(cliente_id):
        cotizacion_id = _entero(request.form.get("cotizacion_id", ""))
        if not cotizacion_id:
            flash("Selecciona una cotización válida.", "error")
            return redirect(url_for("asesor_documentos_cliente", cliente_id=cliente_id))
        cotizacion = mr.obtener_cotizacion(g.db, cotizacion_id, cliente_id)
        if not cotizacion:
            abort(404)
        if "ruc_revisado" in request.form:
            cliente = panel.obtener_contacto(g.db, cliente_id)
            if request.form.get("ruc_revisado", "").strip() != (cliente["ruc"] or "").strip():
                flash("El RUC revisado debe corresponder al cliente seleccionado.", "error")
                return redirect(url_for("asesor_documentos_cliente", cliente_id=cliente_id))
        accion = request.form.get("accion", "")
        if accion == "credito_30":
            solicitud = mr.solicitar_credito(
                g.db, cliente_id, cotizacion_id, 30, actor=f"asesor:{g.usuario['id']}")
            if solicitud.get("estado") == "ESCALADO":
                flash(f"Solicitud de crédito a 30 días enviada al supervisor (ESC-{solicitud['escalamiento_id']:04d}). "
                      "No se registró el pedido; si se aprueba, se emitirá una nueva versión de la cotización.", "atencion")
            elif solicitud.get("motivo") == "SOLICITUD_CREDITO_DESHABILITADA":
                flash("Gerencia deshabilitó temporalmente las nuevas solicitudes de crédito.", "error")
            else:
                flash("No se pudo solicitar crédito para esa cotización.", "error")
            return redirect(url_for("asesor_documentos_cliente", cliente_id=cliente_id))
        medio_pago = request.form.get("medio_pago", "").strip().upper()
        if not medio_pago:
            flash("Selecciona tarjeta o efectivo, o usa la opción para solicitar crédito.", "error")
            return redirect(url_for("asesor_documentos_cliente", cliente_id=cliente_id))
        skus = request.form.getlist("sku")
        cantidades = request.form.getlist("cantidad_oc")
        precios = request.form.getlist("precio_oc")
        if len(skus) != len(cantidades) or len(skus) != len(precios) or len(skus) > 12:
            flash("No se pudo leer el detalle de la OC. Vuelve a revisar las líneas ingresadas.", "error")
            return redirect(url_for("asesor_documentos_cliente", cliente_id=cliente_id))
        lineas_oc = []
        for sku_raw, cantidad_raw, precio_raw in zip(skus, cantidades, precios):
            sku, cantidad_txt, precio_txt = sku_raw.strip().upper()[:80], cantidad_raw.strip(), precio_raw.strip()
            if not sku and not cantidad_txt and not precio_txt:
                continue
            cantidad = (_cantidad_oc_importada(cantidad_txt) if "ruc_revisado" in request.form
                        else _entero(cantidad_txt))
            lineas_oc.append({"sku": sku, "cantidad": cantidad,
                              "precio_unitario": _decimal(precio_txt)})

        resultado = mr.registrar_oc(g.db, cliente_id, cotizacion_id,
                                    request.form.get("oc_ref", "")[:80], lineas_oc,
                                    actor=f"asesor:{g.usuario['id']}",
                                    medio_pago=medio_pago,
                                    entrega=mr.entrega_desde_formulario(request.form),
                                    inventario=app.extensions["inventario"])
        if resultado.get("estado") == mr.PENDIENTE_ENTREGA:
            flash("OC registrada. El cliente debe confirmar los datos de entrega para generar el pedido.", "atencion")
        elif resultado.get("ok") and resultado.get("estado") == "ACEPTADO":
            flash(f"OC validada. Pedido {resultado['codigo']} aceptado por el motor comercial.", "ok")
        elif resultado.get("ok") and resultado.get("estado") == "ALTERNATIVA_PENDIENTE":
            codigo = f"ESC-{resultado['escalamiento_id']:04d}"
            flash(f"La OC coincide, pero hay una excepción de disponibilidad. Se escaló al supervisor ({codigo}).", "atencion")
        elif resultado.get("motivo") == "OC_NO_COINCIDE":
            codigo = f"ESC-{resultado['escalamiento_id']:04d}"
            flash(f"La OC no coincide con la cotización; no se creó el pedido y se avisó al supervisor ({codigo}).", "error")
        else:
            mensajes = {"OC_REF_INVALIDA": "Ingresa una referencia de OC válida (1 a 40 caracteres).",
                        "OC_DUPLICADA": "Esa referencia de OC ya fue registrada para este cliente.",
                        "MEDIO_PAGO_INVALIDO": "Selecciona tarjeta o efectivo, o solicita crédito a 30 días.",
                        "MEDIO_PAGO_NO_COINCIDE": "El medio de pago debe coincidir con la condición aprobada de la cotización.",
                        "CREDITO_REQUIERE_APROBACION": "El crédito debe aprobarlo el supervisor antes de registrar el pedido.",
                        "COTIZACION_NO_VIGENTE": "La cotización ya no está vigente.",
                        "COTIZACION_EXPIRADA": "Se confirmó otra cotización y esta quedó expirada.",
                        "COTIZACION_VENCIDA": "La cotización ya venció.",
                        "VERSION_NO_VIGENTE": "Hay una versión más reciente de esta cotización.",
                        "COTIZACION_YA_USADA": "Esta cotización ya fue convertida en pedido; no se creó otra OC.",
                        "CONDICION_SIN_APROBACION": "La condición de pago requiere una aprobación del supervisor."}
            flash((mensajes | mr.MENSAJES_ENTREGA).get(resultado.get("motivo"), "No se pudo registrar la OC."), "error")
        return redirect(url_for("asesor_documentos_cliente", cliente_id=cliente_id))

    # ------------------------------------------------------------ panel del supervisor
    ETIQUETA_TIPO = {"DESCUENTO": "Descuento", "CREDITO": "Crédito", "FALTANTE": "Faltante de stock",
                     "CANTIDAD_INUSUAL": "Cantidad inusual", "FUERA_CATALOGO": "Fuera de catálogo",
                     "FECHA_ENTREGA": "Fecha de entrega", "OC_NO_COINCIDE": "OC no coincide",
                     "PRECIO_PENDIENTE": "Precio por confirmar", "OTRO": "Otro"}
    ETIQUETA_DECISION = {"OC_CORREGIDA": "OC corregida y vinculada", "APROBAR": "Aprobar", "RECHAZAR": "Rechazar", "PROPONER_PARCIAL": "Proponer entrega parcial al cliente",
                         "PROPONER_ESPERA": "Proponer esperar la reposición",
                         "ATENDER": "Marcar como atendido"}
    MENSAJES = {
        "NO_AUTORIZADO": "No tienes permiso para esta acción.",
        "ESCALAMIENTO_NO_ENCONTRADO": "El escalamiento no existe.",
        "YA_RESUELTO": "Este escalamiento ya fue resuelto por otra persona.",
        "DECISION_NO_PERMITIDA": "Esa decisión no es válida para este tipo de escalamiento.",
        "NOTA_OBLIGATORIA_AL_RECHAZAR": "Para rechazar debes escribir una nota con el motivo: el cliente la verá.",
        "PORCENTAJE_FUERA_DE_TOPE": f"El porcentaje debe ser mayor que 0 y no superar {config.DESCUENTO_MAX_PCT:g} %.",
        "COTIZACION_NO_VIGENTE": "La cotización ya no está vigente (venció o fue reemplazada). Rechaza la solicitud y pide cotizar de nuevo.",
        "DIAS_NO_PERMITIDOS": "Los días de crédito deben ser " + " o ".join(str(d) for d in config.CREDITO_DIAS_PERMITIDOS) + ".",
        "PLAZO_INVALIDO": "Ingresa un rango de 1 a 90 días: el mínimo no puede superar el máximo y debes elegir hábiles o calendario.",
        "ITEMS_INVALIDOS": "Los productos de la solicitud ya no son válidos.",
        "PEDIDO_NO_PENDIENTE": "El pedido ya no está pendiente de alternativa.",
        "SIN_UNIDADES_DISPONIBLES": "No hay unidades disponibles para ofrecer una entrega parcial. Rechaza o espera una reposición.",
        "ALTERNATIVA_YA_RECHAZADA": "El cliente ya rechazó esta opción. Evalúa la alternativa distinta.",
    }

    def _entero(valor):
        try:
            return int(str(valor).strip())
        except (TypeError, ValueError):
            return None

    def _decimal(valor):
        try:
            return float(str(valor).strip().replace(",", "."))
        except (TypeError, ValueError):
            return None

    def _cantidad_oc_importada(valor):
        cantidad = _decimal(valor)
        if cantidad is not None and 0 < cantidad < 10**10 and cantidad.is_integer():
            return int(cantidad)
        return None

    @app.get("/trabajador")
    @requiere_rol("supervisor")
    def trabajador_inicio():
        pendientes = panel.listar_escalamientos(g.db, "ABIERTO")[:5]
        return render_template("trabajador_inicio.html", r=panel.resumen(g.db), pendientes=pendientes, tipos=ETIQUETA_TIPO)

    @app.get("/trabajador/copiloto")
    @requiere_rol("supervisor")
    def supervisor_copiloto():
        sid = g.usuario["id"]
        chat_supervisor.iniciar(g.db, sid)
        return render_template("supervisor_copiloto.html",
                               mensajes=chat_supervisor.historial(g.db, sid),
                               op=chat_supervisor.opciones(
                                   g.db, sid, app.config["COMERCIAL_REPOSICION_HABILITADA"]),
                               cliente_id=chat_supervisor.cliente_seleccionado(g.db, sid))

    @app.post("/trabajador/copiloto/chat")
    @requiere_rol("supervisor")
    def supervisor_copiloto_enviar():
        sid = g.usuario["id"]

        def consultar_finanzas(cli_id, email):
            señal = agentes_integrados.finanzas(cli_id, email)
            registrar_senal_financiera(cli_id, señal, f"supervisor:{sid}")
            return señal

        resultado = chat_supervisor.procesar(
            g.db, sid, texto=request.form.get("texto", ""), accion=request.form.get("accion", ""),
            inventario=app.extensions["inventario"], logistica=app.extensions["logistica_directa"],
            reposicion_habilitada=app.config["COMERCIAL_REPOSICION_HABILITADA"],
            finanzas=consultar_finanzas, orientador=orientar_consulta,
        )
        if resultado.get("abrir_cliente_id"):
            return redirect(url_for("trab_contacto", cli_id=resultado["abrir_cliente_id"]))
        if resultado.get("abrir_cotizacion_id"):
            return redirect(url_for("trab_cotizacion", cot_id=resultado["abrir_cotizacion_id"]))
        if resultado.get("abrir_pedido_id"):
            return redirect(url_for("trab_pedido", ped_id=resultado["abrir_pedido_id"]))
        if resultado.get("abrir_escalamiento_id"):
            return redirect(url_for("trab_escalamiento", esc_id=resultado["abrir_escalamiento_id"]))
        return redirect(url_for("supervisor_copiloto") + "#ultimo")

    @app.post("/trabajador/copiloto/reiniciar")
    @requiere_rol("supervisor")
    def supervisor_copiloto_reiniciar():
        chat_supervisor.reiniciar(g.db, g.usuario["id"])
        return redirect(url_for("supervisor_copiloto") + "#ultimo")

    @app.post("/trabajador/copiloto/documentos")
    @requiere_rol("supervisor")
    def supervisor_copiloto_documentos():
        cli_id = chat_supervisor.cliente_seleccionado(g.db, g.usuario["id"])
        if not cli_id:
            flash("Primero busca y selecciona un cliente en el chat.", "atencion")
        else:
            guardar_pdf_desde_formulario(
                cli_id, f"supervisor:{g.usuario['id']}", "supervisor", g.usuario["id"])
        return redirect(url_for("supervisor_copiloto") + "#ultimo")

    @app.get("/trabajador/reglas-comerciales")
    @requiere_rol("supervisor")
    def trab_reglas_comerciales():
        return render_template("trab_reglas_comerciales.html", controles=mr.controles_comerciales(g.db))

    @app.post("/trabajador/reglas-comerciales")
    @requiere_rol("supervisor")
    def trab_actualizar_reglas_comerciales():
        tipo = request.form.get("tipo", "").strip().upper()
        valor = request.form.get("habilitado", "")
        habilitado = True if valor == "1" else False if valor == "0" else None
        resultado = mr.actualizar_control_comercial(g.db, g.usuario["id"], tipo, habilitado)
        etiquetas = {"DESCUENTO": "descuento", "CREDITO": "crédito"}
        if resultado.get("ok"):
            estado = "habilitadas" if habilitado else "deshabilitadas"
            if resultado.get("cambio"):
                flash(f"Nuevas solicitudes de {etiquetas[tipo]} {estado}. Las solicitudes habilitadas siguen requiriendo aprobación humana.", "ok")
            else:
                flash(f"Las nuevas solicitudes de {etiquetas[tipo]} ya estaban {estado}.", "atencion")
        elif resultado.get("motivo") == "NO_AUTORIZADO":
            abort(403)
        else:
            flash("No reconocí ese control o su estado. No se modificó la configuración.", "error")
        return redirect(url_for("trab_reglas_comerciales"))

    @app.get("/trabajador/solicitudes-web")
    @requiere_rol("supervisor")
    def trab_solicitudes_web():
        estado = request.args.get("estado", "NUEVA")
        estado = estado if estado in ("NUEVA", "ATENDIDA", "TODAS") else "NUEVA"
        return render_template("trab_solicitudes_web.html",
                               filas=solicitudes.listar(g.db, None if estado == "TODAS" else estado), estado=estado)

    @app.get("/trabajador/solicitudes-web/<int:solicitud_id>")
    @requiere_rol("supervisor")
    def trab_solicitud_web(solicitud_id):
        solicitud = solicitudes.obtener(g.db, solicitud_id)
        if not solicitud:
            abort(404)
        return render_template("trab_solicitud_web.html", s=solicitud)

    @app.post("/trabajador/solicitudes-web/<int:solicitud_id>/atender")
    @requiere_rol("supervisor")
    def trab_atender_solicitud_web(solicitud_id):
        resultado = solicitudes.marcar_atendida(g.db, solicitud_id, g.usuario["id"])
        if resultado["ok"]:
            flash("La solicitud quedó marcada como atendida. Contacta al visitante por el canal que corresponda.", "ok")
        elif resultado["motivo"] == "NO_ENCONTRADA":
            abort(404)
        else:
            flash("La solicitud ya estaba atendida.", "atencion")
        return redirect(url_for("trab_solicitud_web", solicitud_id=solicitud_id))

    @app.get("/trabajador/escalamientos")
    @requiere_rol("supervisor")
    def trab_escalamientos():
        estado = request.args.get("estado", "ABIERTO")
        estado = estado if estado in ("ABIERTO", "RESUELTO", "TODOS") else "ABIERTO"
        tipo = request.args.get("tipo", "")
        filas = panel.listar_escalamientos(g.db, None if estado == "TODOS" else estado, tipo or None)
        return render_template("trab_escalamientos.html", filas=filas, estado=estado, tipo=tipo, tipos=ETIQUETA_TIPO)

    @app.get("/trabajador/escalamientos/<int:esc_id>")
    @requiere_rol("supervisor")
    def trab_escalamiento(esc_id):
        e = panel.obtener_escalamiento(g.db, esc_id)
        if not e:
            abort(404)
        vigente = None
        espera_entrega = False
        if e["tipo"] == "OC_NO_COINCIDE" and e["estado"] == "ABIERTO":
            fila = g.db.execute("SELECT id FROM cotizaciones WHERE cliente_id=? AND numero=? AND estado='VIGENTE' "
                                "ORDER BY version DESC LIMIT 1",
                                (e["cliente_id"], e["evidencia"].get("cotizacion"))).fetchone()
            if fila:
                vigente = mr.obtener_cotizacion(g.db, fila["id"], e["cliente_id"])
                if config.CONFIRMAR_ENTREGA_OC:
                    espera_entrega = any(p["oc_ref"] == e["evidencia"].get("oc_ref")
                                         for p in mr.entregas_pendientes(g.db, e["cliente_id"], fila["id"]))
        return render_template("trab_escalamiento.html", e=e, tipos=ETIQUETA_TIPO, etiquetas=ETIQUETA_DECISION,
                               vigente=vigente, espera_entrega=espera_entrega,
                               tope=config.DESCUENTO_MAX_PCT, dias=config.CREDITO_DIAS_PERMITIDOS)

    @app.post("/trabajador/escalamientos/<int:esc_id>/oc-corregida")
    @requiere_rol("supervisor")
    def trab_oc_corregida(esc_id):
        e = panel.obtener_escalamiento(g.db, esc_id)
        if not e or e["tipo"] != "OC_NO_COINCIDE":
            abort(404)
        skus = request.form.getlist("sku")
        cantidades = request.form.getlist("cantidad_oc")
        precios = request.form.getlist("precio_oc")
        if not 0 < len(skus) == len(cantidades) == len(precios) <= 100:
            abort(400)
        r = mr.registrar_oc(
            g.db, e["cliente_id"], request.form.get("cotizacion_id", type=int), e["evidencia"]["oc_ref"],
            [{"sku": sku.strip().upper(), "cantidad": _entero(cantidad), "precio_unitario": _decimal(precio)}
             for sku, cantidad, precio in zip(skus, cantidades, precios)],
            actor=f"supervisor:{g.usuario['id']}", medio_pago=request.form.get("medio_pago", ""),
            entrega=mr.entrega_desde_formulario(request.form),
            correccion={"id": esc_id, "supervisor": g.usuario["id"], "nota": request.form.get("nota", "")[:500]},
            inventario=app.extensions["inventario"])
        if r.get("estado") == mr.PENDIENTE_ENTREGA:
            flash("OC corregida validada. El cliente debe confirmar la entrega antes de generar el pedido.", "atencion")
        elif r["ok"]:
            flash(f"OC corregida vinculada al pedido {r['codigo']}. "
                  + ("Pedido aceptado." if r["estado"] == "ACEPTADO" else "Disponibilidad pendiente de revisión."), "ok")
        else:
            diferencias = " · ".join(textos.diferencia(d) for d in r.get("diferencias", []))
            flash("La OC sigue pendiente. " + (diferencias or mr.MENSAJES_ENTREGA.get(r["motivo"], r["motivo"])), "error")
        return redirect(url_for("trab_escalamiento", esc_id=esc_id))

    @app.post("/trabajador/escalamientos/<int:esc_id>/resolver")
    @requiere_rol("supervisor")
    def trab_resolver(esc_id):
        if not panel.obtener_escalamiento(g.db, esc_id):
            abort(404)
        params = {}
        if request.form.get("pct", "").strip():
            params["pct"] = _decimal(request.form["pct"])
        if request.form.get("dias", "").strip():
            params["dias"] = _entero(request.form["dias"])
        if request.form.get("plazo_min_dias", "").strip():
            params["plazo_min_dias"] = _entero(request.form["plazo_min_dias"])
        if request.form.get("plazo_max_dias", "").strip():
            params["plazo_max_dias"] = _entero(request.form["plazo_max_dias"])
        if request.form.get("plazo_unidad", "").strip():
            params["plazo_unidad"] = request.form["plazo_unidad"]
        r = mr.resolver_escalamiento(g.db, esc_id, g.usuario["id"],      # el supervisor sale de la sesión
                                     request.form.get("decision", ""), request.form.get("nota", "")[:500], params,
                                     inventario=app.extensions["inventario"])
        if r["ok"]:
            flash("Decisión registrada: " + ETIQUETA_DECISION.get(r["decision"], r["decision"]).lower() + ".", "ok")
        else:
            flash(MENSAJES.get(r["motivo"], "No se pudo registrar la decisión."), "error")
        return redirect(url_for("trab_escalamiento", esc_id=esc_id))

    @app.get("/trabajador/cotizaciones")
    @requiere_rol("supervisor")
    def trab_cotizaciones():
        estado = request.args.get("estado", "")
        estado = estado if estado in ("VIGENTE", "VENCIDA", "SUPERSEDIDA", "CONVERTIDA", "EXPIRADA") else ""
        q = request.args.get("q", "").strip()[:60]
        solo_ultima = request.args.get("versiones", "") == "ultima"
        filas = panel.listar_cotizaciones_todas(g.db, estado or None, q or None, solo_ultima)
        return render_template("trab_cotizaciones.html", filas=filas, estado=estado, q=q,
                               solo_ultima=solo_ultima)

    @app.get("/trabajador/cotizaciones/<int:cot_id>")
    @requiere_rol("supervisor")
    def trab_cotizacion(cot_id):
        c = panel.obtener_cotizacion_cualquiera(g.db, cot_id)
        if not c:
            abort(404)
        if c["pedido_id"]:
            pedido = panel.obtener_pedido_cualquiera(g.db, c["pedido_id"])
            c["pedido_codigo"] = pedido["codigo"] if pedido else ""
            c["oc_ref"] = pedido["oc_ref"] if pedido else ""
        correo = ""
        if enviador_correo.habilitado and c["estado"] == "VIGENTE":
            correo = correo_cotizaciones.destinatario(panel.obtener_contacto(g.db, c["cliente"]["id"]))
        return render_template("trab_cotizacion.html", c=c, tipos=ETIQUETA_TIPO, correo_cotizacion=correo)

    @app.get("/trabajador/pedidos")
    @requiere_rol("supervisor")
    def trab_pedidos():
        estado = request.args.get("estado", "")
        validos = ("ACTIVOS", "ESPERA_REPOSICION", "EN_VALIDACION", "ALTERNATIVA_PENDIENTE", "ALTERNATIVA_PROPUESTA",
                   "ACEPTADO_PARCIAL", "ACEPTADO", "RECHAZADO", "CANCELADO", "HISTORIAL")
        estado = estado if estado in validos else ""
        q = request.args.get("q", "").strip()[:60]
        return render_template("trab_pedidos.html", filas=panel.listar_pedidos_todos(g.db, estado or None, q or None),
                               estado=estado, validos=validos, q=q)

    @app.get("/trabajador/pedidos/<int:ped_id>")
    @requiere_rol("supervisor")
    def trab_pedido(ped_id):
        p = panel.obtener_pedido_cualquiera(g.db, ped_id)
        if not p:
            abort(404)
        if p["estado"] in ("ACEPTADO", "ACEPTADO_PARCIAL"):
            logistica = actualizar_logistica_pedido(p, f"supervisor:{g.usuario['id']}")
            p = panel.obtener_pedido_cualquiera(g.db, ped_id)
            p["logistica"] = logistica
        return render_template("trab_pedido.html", p=p, tipos=ETIQUETA_TIPO)

    @app.post("/trabajador/pedidos/<int:ped_id>/completar-saldo")
    @requiere_rol("supervisor")
    def trab_completar_saldo(ped_id):
        if not panel.obtener_pedido_cualquiera(g.db, ped_id):
            abort(404)
        r = mr.completar_saldo(g.db, g.usuario["id"], ped_id, inventario=app.extensions["inventario"])
        if r["ok"]:
            flash("Saldo completado: el pedido quedó aceptado con todo el stock separado.", "ok")
        elif r["motivo"] == "SALDO_NO_DISPONIBLE":
            flash("Aún no hay stock suficiente para el saldo. Registra primero la reposición.", "error")
        else:
            flash("Este pedido no admite completar saldo.", "error")
        return redirect(url_for("trab_pedido", ped_id=ped_id))

    @app.get("/trabajador/contactos")
    @requiere_rol("supervisor")
    def trab_contactos():
        q = request.args.get("q", "").strip()[:60]
        estado = request.args.get("estado", "ACTIVOS").strip().upper()
        if estado not in ("ACTIVOS", "ARCHIVADOS", "TODOS"):
            estado = "ACTIVOS"
        return render_template("trab_contactos.html", filas=panel.listar_contactos(g.db, q, estado), q=q,
                               estado=estado)

    @app.get("/trabajador/contactos/<int:cli_id>")
    @requiere_rol("supervisor")
    def trab_contacto(cli_id):
        actualizar_logistica_cliente(cli_id, f"supervisor:{g.usuario['id']}")
        c = panel.obtener_contacto(g.db, cli_id)
        if not c:
            abort(404)
        return render_template("trab_contacto.html", c=c, tipos=ETIQUETA_TIPO, finanzas=None,
                               archivos_pdf=documentos_pdf.listar(g.db, cli_id))

    @app.post("/trabajador/contactos/<int:cli_id>/datos-legales")
    @requiere_rol("supervisor")
    def trab_actualizar_datos_legales(cli_id):
        resultado = gestion_contactos.actualizar_legales(
            g.db, cli_id, request.form, f"supervisor:{g.usuario['id']}", "supervisor")
        if resultado.get("ok"):
            flash("Razón social y RUC actualizados por el supervisor.", "ok")
        elif resultado.get("motivo") == "NO_ENCONTRADO":
            abort(404)
        elif resultado.get("errores"):
            flash(" ".join(resultado["errores"].values()), "error")
        else:
            abort(403)
        return redirect(url_for("trab_contacto", cli_id=cli_id))

    @app.post("/trabajador/contactos/<int:cli_id>/documentos")
    @requiere_rol("supervisor")
    def trab_cargar_documento(cli_id):
        if not panel.obtener_contacto(g.db, cli_id):
            abort(404)
        guardar_pdf_desde_formulario(cli_id, f"supervisor:{g.usuario['id']}", "supervisor", g.usuario["id"])
        return redirect(url_for("trab_contacto", cli_id=cli_id) + "#documentos-pdf")

    @app.post("/trabajador/contactos/<int:cli_id>/finanzas")
    @requiere_rol("supervisor")
    def trab_consultar_finanzas(cli_id):
        c = panel.obtener_contacto(g.db, cli_id)
        if not c:
            abort(404)
        resultado = agentes_integrados.finanzas(cli_id, c.get("email", ""))
        registrar_senal_financiera(cli_id, resultado, f"supervisor:{g.usuario['id']}")
        return render_template("trab_contacto.html", c=c, tipos=ETIQUETA_TIPO, finanzas=resultado,
                               archivos_pdf=documentos_pdf.listar(g.db, cli_id))

    @app.get("/trabajador/stock")
    @requiere_rol("supervisor")
    def trab_stock():
        q = request.args.get("q", "").strip()[:60]
        filtro = request.args.get("filtro", "")
        filtro = filtro if filtro in ("agotado", "bajo", "separado") else ""
        stock_logistico = stock_logistico_catalogo(refrescar=request.args.get("actualizar_stock") == "1")
        filas = adjuntar_stock_logistico(panel.stock_completo(g.db, q, filtro or None), stock_logistico)
        return render_template("trab_stock.html", filas=filas, q=q, filtro=filtro,
                               umbral=panel.UMBRAL_BAJO,
                               solicitudes_reposicion=panel.solicitudes_reposicion(g.db),
                               comercial_reposicion_habilitada=app.config["COMERCIAL_REPOSICION_HABILITADA"],
                               logistica_conectada=cliente_logistica.habilitado,
                               logistica_cache_segundos=cliente_logistica.cache_segundos)

    @app.post("/trabajador/stock/reponer")
    @requiere_rol("supervisor")
    def trab_reponer():
        if not app.config["COMERCIAL_REPOSICION_HABILITADA"]:
            flash("Las solicitudes de reposición desde Comercial están desactivadas en la configuración.", "atencion")
            return redirect(url_for("trab_stock"))
        r = mr.solicitar_reposicion(g.db, g.usuario["id"], request.form.get("sku", ""),
                                    _entero(request.form.get("cantidad")), request.form.get("motivo", ""))
        if r["ok"]:
            flash(f"Solicitud {r['codigo']} registrada como pendiente para Logística. El inventario no se modificó; el envío al agente requiere la conexión con el Orquestador.", "ok")
        elif r["motivo"] == "CANTIDAD_INVALIDA":
            flash("Ingresa una cantidad entera mayor que cero para solicitar la reposición.", "error")
        elif r["motivo"] == "PRODUCTO_NO_ENCONTRADO":
            flash("Ese producto no existe.", "error")
        else:
            flash(MENSAJES["NO_AUTORIZADO"], "error")
        return redirect(url_for("trab_stock"))

    @app.get("/trabajador/bitacora")
    @requiere_rol("supervisor")
    def trab_bitacora():
        q = request.args.get("q", "").strip()[:60]
        accion = request.args.get("accion", "")[:40]
        pagina = _entero(request.args.get("pagina")) or 1
        return render_template("trab_bitacora.html", b=panel.bitacora(g.db, q, accion or None, pagina), q=q, accion=accion,
                               acciones=panel.acciones_bitacora(g.db))

    @app.get("/trabajador/bitacora.csv")
    @requiere_rol("supervisor")
    def trab_bitacora_descargar():
        return _descargar_bitacora(g.db, actor=None, nombre="bitacora_supervisor.csv")

    @app.get("/copiloto/bitacora")
    @requiere_rol("asesor")
    def asesor_bitacora():
        actor = f"asesor:{g.usuario['id']}"
        q = request.args.get("q", "").strip()[:60]
        accion = request.args.get("accion", "")[:40]
        pagina = _entero(request.args.get("pagina")) or 1
        return render_template("asesor_bitacora.html", b=panel.bitacora(g.db, q, accion or None, pagina, actor=actor),
                               q=q, accion=accion, acciones=panel.acciones_bitacora(g.db, actor=actor))

    @app.get("/copiloto/bitacora.csv")
    @requiere_rol("asesor")
    def asesor_bitacora_descargar():
        actor = f"asesor:{g.usuario['id']}"
        return _descargar_bitacora(g.db, actor=actor, nombre="bitacora_asesor.csv")

    def _descargar_bitacora(conn, actor, nombre):
        salida = io.StringIO(newline="")
        escritor = csv.writer(salida)
        escritor.writerow(("fecha", "actor", "accion", "objeto", "resultado", "detalle"))
        sql = "SELECT fecha,actor,accion,objeto,resultado,detalle FROM bitacora"
        args = ()
        if actor:
            sql += " WHERE actor=?"
            args = (actor,)
        sql += " ORDER BY id"
        for fila in conn.execute(sql, args):
            valores = []
            for valor in fila:
                s = str(valor or "")
                if s[:1] in ("=", "+", "-", "@", "\t", "\r"):
                    s = "'" + s
                valores.append(s)
            escritor.writerow(valores)
        return Response("\ufeff" + salida.getvalue(), mimetype="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{nombre}"'})

    def _enviar_pdf(contenido, nombre, accion, objeto):
        rol = g.usuario["rol"]
        actor_id = g.usuario["cliente_id"] if rol == "cliente" else g.usuario["id"]
        registrar(g.db, f"{rol}:{actor_id}", accion, objeto, "OK")
        respuesta = send_file(io.BytesIO(contenido), mimetype="application/pdf", as_attachment=True,
                              download_name=nombre, max_age=0)
        respuesta.headers["Cache-Control"] = "private, no-store"
        respuesta.headers["X-Content-Type-Options"] = "nosniff"
        return respuesta

    def _cliente_pdf(cliente_id):
        fila = g.db.execute(
            "SELECT empresa,ruc,direccion,telefono,representante FROM clientes WHERE id=?", (cliente_id,)
        ).fetchone()
        return dict(fila) if fila else None

    def _nombre_pdf(prefijo, codigo):
        limpio = re.sub(r"[^A-Za-z0-9._-]+", "-", str(codigo or "documento")).strip("-._") or "documento"
        return f"{prefijo}-{limpio}.pdf"

    @app.get("/documentos/cotizaciones/<int:cot_id>.pdf")
    @requiere_roles("cliente", "asesor", "supervisor")
    def descargar_cotizacion_pdf(cot_id):
        if g.usuario["rol"] == "cliente":
            cliente_id = g.usuario["cliente_id"]
            cotizacion = mr.obtener_cotizacion(g.db, cot_id, cliente_id)
        else:
            cotizacion = panel.obtener_cotizacion_cualquiera(g.db, cot_id)
            cliente_id = g.db.execute("SELECT cliente_id FROM cotizaciones WHERE id=?", (cot_id,)).fetchone()
            cliente_id = cliente_id["cliente_id"] if cliente_id else None
        cliente = _cliente_pdf(cliente_id) if cotizacion and cliente_id else None
        if not cotizacion or not cliente:
            abort(404)
        contenido = generador_pdf.cotizacion_pdf(cotizacion, cliente)
        return _enviar_pdf(contenido, _nombre_pdf("cotizacion", cotizacion.get("codigo")),
                           "DESCARGAR_PDF_COTIZACION", f"cotizacion:{cot_id}")

    @app.post("/documentos/cotizaciones/<int:cot_id>/correo")
    @requiere_roles("asesor", "supervisor")
    def enviar_cotizacion_correo(cot_id):
        cotizacion = panel.obtener_cotizacion_cualquiera(g.db, cot_id)
        if not cotizacion:
            abort(404)
        cliente_id = cotizacion["cliente"]["id"]
        rol = g.usuario["rol"]
        destino = (url_for("asesor_documentos_cliente", cliente_id=cliente_id, _anchor=f"cotizacion-{cot_id}")
                   if rol == "asesor" else url_for("trab_cotizacion", cot_id=cot_id))
        if not enviador_correo.habilitado:
            flash("El envío de cotizaciones por correo está desactivado.", "error")
        elif cotizacion["estado"] != "VIGENTE":
            flash("Solo se pueden enviar cotizaciones vigentes.", "error")
        else:
            cliente = panel.obtener_contacto(g.db, cliente_id)
            direccion = correo_cotizaciones.destinatario(cliente)
            if not direccion or direccion != request.form.get("correo_confirmado"):
                flash("Revisa el correo registrado en la ficha del cliente antes de enviar.", "error")
            else:
                estado = correo_cotizaciones.enviar_cotizacion_manual(
                    g.db, enviador_correo, cot_id, direccion, f"{rol}:{g.usuario['id']}")
                mensajes = {
                    "ENVIADO": "El servidor de correo aceptó la cotización.",
                    "NO_ENVIADO": "No se pudo enviar la cotización. Puedes volver a intentarlo.",
                    "SIN_CONFIRMACION": "No se pudo confirmar el envío. Revisa el buzón antes de reenviar.",
                    "ENVIANDO": "Ya se registró un intento de envío. Revisa el buzón si no se confirma.",
                    "PENDIENTE": "La cotización está en la cola de correo.",
                    "OMITIDO": "Revisa el correo de contacto de la ficha del cliente.",
                }
                flash(mensajes[estado], "ok" if estado == "ENVIADO" else "error")
        return redirect(destino)

    def _pedido_y_cotizacion_pdf(ped_id):
        if g.usuario["rol"] == "cliente":
            cliente_id = g.usuario["cliente_id"]
            pedido = mr.obtener_pedido(g.db, ped_id, cliente_id)
        else:
            pedido = panel.obtener_pedido_cualquiera(g.db, ped_id)
            cliente_id = pedido["cliente"]["id"] if pedido else None
        if not pedido or not cliente_id:
            abort(404)
        cotizacion = mr.obtener_cotizacion(g.db, pedido["cotizacion_id"], cliente_id)
        cliente = _cliente_pdf(cliente_id)
        if not cotizacion or not cliente:
            abort(404)
        pedido["cliente_id"] = cliente_id
        return pedido, cotizacion, cliente

    @app.get("/documentos/pedidos/<int:ped_id>.pdf")
    @requiere_roles("cliente", "asesor", "supervisor")
    def descargar_pedido_pdf(ped_id):
        pedido, cotizacion, cliente = _pedido_y_cotizacion_pdf(ped_id)
        contenido = generador_pdf.pedido_pdf(pedido, cotizacion, cliente)
        return _enviar_pdf(contenido, _nombre_pdf("pedido", pedido.get("codigo")),
                           "DESCARGAR_PDF_PEDIDO", f"pedido:{ped_id}")

    @app.get("/documentos/ots-segcal/<int:ped_id>.pdf")
    @requiere_roles("cliente", "asesor", "supervisor")
    def descargar_ot_segcal_pdf(ped_id):
        pedido, cotizacion, cliente = _pedido_y_cotizacion_pdf(ped_id)
        contenido = generador_pdf.oc_segcal_pdf(pedido, cliente, cotizacion, titulo="ORDEN DE TRABAJO SEGCAL")
        return _enviar_pdf(contenido, _nombre_pdf("ot-segcal", pedido.get("codigo")),
                           "DESCARGAR_PDF_OT_SEGCAL", f"pedido:{ped_id}")

    @app.get("/documentos/ocs-segcal/<int:ped_id>.pdf")
    @requiere_roles("cliente", "asesor", "supervisor")
    def descargar_oc_segcal_pdf(ped_id):
        pedido, cotizacion, cliente = _pedido_y_cotizacion_pdf(ped_id)
        pedido["id_orden_logistica"] = logistica_directa.id_orden_desde_referencia(
            pedido.get("oc_ref"), pedido.get("creado"))
        pedido["estimacion_entrega"] = mr.estimacion_entrega(
            g.db, "PEDIDO", ped_id, pedido["cliente_id"])
        contenido = generador_pdf.oc_segcal_pdf(pedido, cliente, cotizacion)
        return _enviar_pdf(contenido, _nombre_pdf("oc-segcal", pedido.get("codigo")),
                           "DESCARGAR_PDF_OC_SEGCAL", f"pedido:{ped_id}")

    @app.get("/documentos/adjuntos/<int:archivo_id>.pdf")
    def descargar_archivo_pdf(archivo_id):
        archivo = documentos_pdf.obtener(g.db, archivo_id)
        if not archivo:
            abort(404)
        if g.usuario:
            if g.usuario["rol"] == "cliente" and archivo["cliente_id"] != g.usuario["cliente_id"]:
                abort(404)
            if g.usuario["rol"] not in ("cliente", "asesor", "supervisor"):
                abort(404)
            rol = g.usuario["rol"]
            actor_id = g.usuario["cliente_id"] if rol == "cliente" else g.usuario["id"]
        else:
            if session.get("visitante_cliente_id") != archivo["cliente_id"]:
                abort(404)
            fila = g.db.execute("SELECT es_visitante FROM clientes WHERE id=?", (archivo["cliente_id"],)).fetchone()
            if not fila or not fila["es_visitante"]:
                abort(404)
            rol, actor_id = "visitante", archivo["cliente_id"]
        ruta = documentos_pdf.ruta_archivo(app.config["DOCUMENTOS_PDF_DIR"], archivo["clave_archivo"])
        if not ruta:
            abort(404)
        contenido = ruta.read_bytes()
        if len(contenido) != archivo["tamano"] or hashlib.sha256(contenido).hexdigest() != archivo["sha256"]:
            abort(404)
        registrar(g.db, f"{rol}:{actor_id}", "DESCARGAR_PDF_ADJUNTO", f"documento:{archivo_id}", "OK")
        respuesta = send_file(io.BytesIO(contenido), mimetype="application/pdf", as_attachment=True,
                              download_name=archivo["nombre_original"], max_age=0)
        respuesta.headers["Cache-Control"] = "private, no-store"
        respuesta.headers["X-Content-Type-Options"] = "nosniff"
        return respuesta

    # ------------------------------------------------------------ errores
    @app.errorhandler(400)
    def e400(_e):
        return render_template("error.html", codigo=400, mensaje="Solicitud no válida o sesión expirada. Recarga la página."), 400

    @app.errorhandler(403)
    def e403(_e):
        return render_template("error.html", codigo=403, mensaje="No tienes permiso para ver esta página."), 403

    @app.errorhandler(404)
    def e404(_e):
        return render_template("error.html", codigo=404, mensaje="Página no encontrada."), 404

    return app

