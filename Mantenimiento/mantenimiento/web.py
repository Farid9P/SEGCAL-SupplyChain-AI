"""Portal local, formularios, chat y documentos del Agente de Mantenimiento."""
import hmac
import secrets
from contextlib import closing
from datetime import timedelta
from io import BytesIO
from pathlib import Path

from flask import Flask, abort, flash, g, redirect, render_template, request, send_file, session, url_for

from . import chat, documentos, ia
from .api_logistica import api_logistica
from .base import ahora, conectar, configuracion, preparar, transaccion
from .servicio import ACCIONES, ESTADOS, TIPOS, ErrorRegla, Servicio, normalizar, normalizar_placa


def crear_app(interprete=None, **ajustes):
    app = Flask(__name__)
    app.config.update(configuracion(), SECRET_KEY=secrets.token_hex(32), MAX_CONTENT_LENGTH=6 * 1024 * 1024,
                      SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict",
                      SESSION_COOKIE_NAME="segcal_mantenimiento")
    app.config.update(ajustes)
    app.register_blueprint(api_logistica)
    if interprete is None and not app.testing:
        interprete = ia.crear_interprete(app.config)
    app.extensions["mantenimiento_ia"] = interprete
    app.add_template_filter(documentos.fecha_visible, "fecha")
    ruta_db = Path(app.config["DB"])
    ruta_db.parent.mkdir(parents=True, exist_ok=True)
    with closing(conectar(ruta_db)) as db:
        preparar(db, app.config["DATOS_DEMO"])

    @app.before_request
    def contexto_peticion():
        if request.host.lower().partition(":")[0] not in ("127.0.0.1", "localhost"):
            abort(400)
        if request.method == "POST":
            ficha = session.get("csrf", "")
            recibido = request.form.get("csrf", "")
            if not ficha or not hmac.compare_digest(recibido.encode(), ficha.encode()):
                abort(400)
        if request.endpoint != "static":
            g.db = conectar(ruta_db)
            g.servicio = Servicio(g.db, app.config["ESTANTERIAS"])

    @app.teardown_appcontext
    def cerrar_conexion(_error):
        db = g.pop("db", None)
        if db is not None:
            db.close()

    @app.after_request
    def cabeceras(respuesta):
        respuesta.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
        respuesta.headers["X-Content-Type-Options"] = "nosniff"
        respuesta.headers["Referrer-Policy"] = "same-origin"
        if request.endpoint != "static":
            respuesta.headers["Cache-Control"] = "no-store"
        return respuesta

    @app.context_processor
    def contexto_vista():
        def token():
            if "csrf" not in session:
                session["csrf"] = secrets.token_urlsafe(24)
            return session["csrf"]

        return {"csrf": token, "estanterias": app.config["ESTANTERIAS"], "tipos": TIPOS,
                "estado": lambda valor: ESTADOS.get(valor, valor),
                "hoy": ahora().date().isoformat()}

    @app.errorhandler(413)
    def archivo_grande(_error):
        return render_template("error.html", titulo="Archivo demasiado grande",
                               detalle="El límite por adjunto es de 5 MB."), 413

    @app.errorhandler(404)
    def ruta_no_disponible(_error):
        return render_template("error.html", titulo="Registro no disponible",
                               detalle="Revisa la referencia o vuelve al resumen de mantenimiento."), 404

    def buscar_documento(codigo):
        try:
            return g.servicio.documento(codigo)
        except ErrorRegla:
            abort(404)

    @app.get("/")
    def inicio():
        s = g.servicio
        activos = s.activos()
        semana = (ahora().date() + timedelta(days=7)).isoformat()
        planes = [p for p in s.registros("PM", abiertos=True) if p["proxima"] <= semana]
        averias = s.registros("AV", abiertos=True)
        ordenes = s.registros("OM", abiertos=True)
        return render_template("inicio.html", activos=activos, planes=planes, averias=averias, ordenes=ordenes)

    @app.get("/ayuda")
    def ayuda():
        return render_template("ayuda.html")

    @app.get("/activos")
    def activos():
        incluir_bajas = request.args.get("bajas") == "1"
        tipo = request.args.get("tipo", "")
        q = request.args.get("q", "")[:80]
        filas = g.servicio.activos(incluir_bajas)
        if tipo:
            filas = [f for f in filas if f["tipo"] == tipo]
        if q.strip():
            busqueda = normalizar(q)
            try:
                placa_buscada = normalizar_placa(q)
            except ErrorRegla:
                placa_buscada = ""
            filas = [f for f in filas if busqueda in normalizar(
                " ".join((f["codigo"], f["nombre"], f["identificacion"], f["placa"] or "")))
                or (placa_buscada and placa_buscada == f["placa"])]
        return render_template("activos.html", filas=filas, bajas=incluir_bajas, tipo=tipo, q=q)

    @app.get("/calendario")
    def calendario():
        return render_template("calendario.html", planes=g.servicio.registros("PM"),
                               ordenes=g.servicio.registros("OM"))

    @app.get("/averias")
    def averias():
        return render_template("averias.html", averias=g.servicio.registros("AV"),
                               ordenes=g.servicio.registros("OM"))

    @app.get("/historial")
    def historial():
        codigo = request.args.get("activo", "")[:24]
        activo_id = None
        if codigo:
            tipo, ficha = buscar_documento(codigo)
            if tipo != "ACTIVO":
                abort(404)
            activo_id = ficha["id"]
        return render_template("historial.html", filas=g.servicio.historial(activo_id), codigo=codigo)

    @app.get("/registros/<codigo>")
    def detalle(codigo):
        tipo, doc = buscar_documento(codigo)
        titulo, campos = documentos.campos_documento(tipo, doc, g.servicio)
        adjuntos = g.db.execute("SELECT id,nombre,fecha FROM adjuntos WHERE referencia=? ORDER BY id DESC",
                               (doc["codigo"],)).fetchall()
        if tipo == "ACTIVO":
            extra = {"disponibilidad": g.servicio.disponibilidad(doc),
                     "planes": g.servicio.registros("PM", doc["id"]),
                     "averias": g.servicio.registros("AV", doc["id"]),
                     "ordenes": g.servicio.registros("OM", doc["id"])}
        else:
            extra = {}
        return render_template("detalle.html", tipo=tipo, doc=doc, titulo=titulo, campos=campos,
                               adjuntos=adjuntos, **extra)

    @app.route("/operaciones/<accion>", methods=["GET", "POST"])
    def operacion(accion):
        if accion not in ACCIONES or (accion == "nivel" and not app.config["ESTANTERIAS"]):
            abort(404)
        titulo = ACCIONES[accion][0]
        campos = chat.campos_chat(accion, g.servicio)
        error = ""
        if request.method == "POST":
            datos = request.form.to_dict()
            try:
                codigo, mensaje = g.servicio.aplicar(accion, datos)
                flash(mensaje, "ok")
                return redirect(url_for("detalle", codigo=codigo))
            except ErrorRegla as exc:
                error = str(exc)
        else:
            datos = {campo.clave: request.args.get(campo.clave, "")[:120] for campo in campos}
            origen = {"editar_activo": "activo", "editar_plan": "plan", "estado_plan": "plan",
                      "reprogramar": "orden", "cerrar": "orden"}.get(accion)
            if origen and datos.get(origen):
                _, ficha = buscar_documento(datos[origen])
                valores = {f.clave: ficha.get(f.clave) for f in campos if f.clave in ficha}
                if accion == "estado_plan":
                    valores["habilitar"] = "NO" if ficha.get("habilitado") else "SI"
                for clave, valor in valores.items():
                    if valor is not None:
                        datos[clave] = valor
            if accion == "alta" and not app.config["ESTANTERIAS"]:
                datos["tipo"] = "VEHICULO"
        campos = chat.campos_chat(accion, g.servicio, datos)
        return render_template("formulario.html", titulo=titulo, accion=accion, campos=campos, datos=datos,
                               error=error), 400 if error else 200

    def conversacion():
        if "conversacion" not in session:
            session["conversacion"] = secrets.token_hex(16)
            chat.guardar(g.db, session["conversacion"], "asistente", chat.SALUDO)
        return session["conversacion"]

    @app.route("/asistente", methods=["GET", "POST"])
    def asistente():
        canal = conversacion()
        borrador = session.get("chat_borrador", {})
        if request.method == "POST":
            texto = request.form.get("texto", "")[:360].strip()
            boton = request.form.get("boton") or None
            etiquetas = dict(chat.RAPIDAS + chat.OTRAS_RAPIDAS) | {k: v[0] for k, v in ACCIONES.items()}
            etiquetas.update(chat.OPCIONES_RETORNO, confirmar="Confirmar", corregir="Corregir", reiniciar="Volver al menú")
            if texto or boton:
                chat.guardar(g.db, canal, "trabajador", texto or etiquetas.get(boton, boton))
                try:
                    mensaje, borrador, enlaces = chat.turno(g.servicio, texto, borrador, boton, interprete)
                except ErrorRegla as error:
                    mensaje, enlaces = str(error), ()
                session["chat_borrador"] = borrador
                chat.guardar(g.db, canal, "asistente", mensaje, enlaces)
            return redirect(url_for("asistente", _anchor="ultimo"))
        campos = chat.campos_chat(borrador["accion"], g.servicio, borrador["datos"]) if borrador.get("accion") else ()
        pendiente = next((f for f in campos if f.clave not in borrador["datos"]), None)
        if borrador.get("subida"):
            buscar_documento(borrador["subida"])
        return render_template("asistente.html", mensajes=chat.historial_chat(g.db, canal), rapidas=chat.RAPIDAS,
                               otras_rapidas=chat.OTRAS_RAPIDAS,
                               borrador=borrador, pendiente=pendiente,
                               listo=bool(campos and not pendiente), opciones_retorno=chat.OPCIONES_RETORNO,
                               proveedor_ia=interprete.modo if interprete and interprete.disponible() else None)

    @app.post("/registros/<codigo>/adjuntar")
    def adjuntar(codigo):
        _, ficha = buscar_documento(codigo)
        codigo = ficha["codigo"]
        desde_chat = request.form.get("desde_chat") == "1"
        try:
            nombre, mime, contenido = documentos.archivo_validado(request.files.get("archivo"))
            with transaccion(g.db):
                g.db.execute("""INSERT INTO adjuntos(referencia,nombre,mime,contenido,fecha)
                                VALUES (?,?,?,?,?)""", (codigo, nombre, mime, contenido, ahora().isoformat(timespec="seconds")))
            flash(f"Documento adjuntado a {codigo}.", "ok")
            if desde_chat:
                session.pop("chat_borrador", None)
                chat.guardar(g.db, conversacion(), "asistente", f"Adjunté {nombre} a {codigo}.",
                             [(f"Abrir {codigo}", url_for("detalle", codigo=codigo))])
        except ErrorRegla as error:
            flash(str(error), "error")
        return redirect(url_for("asistente", _anchor="ultimo") if desde_chat else url_for("detalle", codigo=codigo))

    @app.get("/adjuntos/<int:archivo_id>")
    def descargar_adjunto(archivo_id):
        fila = g.db.execute("SELECT * FROM adjuntos WHERE id=?", (archivo_id,)).fetchone()
        if not fila:
            abort(404)
        buscar_documento(fila["referencia"])
        return send_file(BytesIO(fila["contenido"]), mimetype=fila["mime"], as_attachment=True,
                         download_name=fila["nombre"], max_age=0)

    @app.get("/registros/<codigo>/pdf")
    def pdf(codigo):
        tipo, ficha = buscar_documento(codigo)
        titulo, filas = documentos.campos_documento(tipo, ficha, g.servicio)
        texto = documentos.generar_pdf(titulo, ficha["codigo"], filas)
        return send_file(BytesIO(texto), mimetype="application/pdf", as_attachment=True,
                         download_name=f"{ficha['codigo']}.pdf", max_age=0)

    @app.get("/exportar/<informe>.csv")
    def exportar(informe):
        s = g.servicio
        if informe == "inventario":
            cabecera = ("Código", "Nombre", "Tipo", "Identificación", "Ubicación", "Responsable", "Estado",
                        "Total posiciones", "Posiciones habilitadas", "Fecha de alta", "Fecha de baja")
            filas = [(a["codigo"], a["nombre"], TIPOS[a["tipo"]], a["identificacion"], a["ubicacion"],
                      a["responsable"], ESTADOS[a["estado"]], a["capacidad"], a["habilitadas"],
                      a["fecha_alta"], a["fecha_baja"]) for a in s.activos(True)]
        elif informe == "calendario":
            cabecera = ("Código", "Activo", "Tipo", "Trabajo", "Fecha programada", "Regreso estimado", "Responsable", "Estado")
            filas = [(p["codigo"], p["activo_codigo"], "Plan", p["tarea"], p["proxima"], None, p["responsable"],
                      "Habilitado" if p["habilitado"] else "En pausa") for p in s.registros("PM")]
            filas += [(o["codigo"], o["activo_codigo"], "Orden", o["tarea"], o["programada"], o["estimada"],
                       o["responsable"], ESTADOS[o["estado"]]) for o in s.registros("OM")]
            filas.sort(key=lambda f: (f[4], f[0]))
        elif informe == "historial":
            activo = request.args.get("activo", "")[:24]
            activo_id = None
            if activo:
                tipo, ficha = buscar_documento(activo)
                if tipo != "ACTIVO":
                    abort(404)
                activo_id = ficha["id"]
            cabecera = ("Fecha", "Activo", "Evento", "Referencia", "Estado anterior", "Estado nuevo",
                        "Posiciones antes", "Posiciones habilitadas", "Responsable", "Motivo")
            filas = [(h["fecha"], h["activo_codigo"], h["evento"], h["referencia"],
                      ESTADOS.get(h["anterior"], ""), ESTADOS[h["nuevo"]], h["anteriores"], h["habilitadas"],
                      h["responsable"], h["motivo"]) for h in s.historial(activo_id)]
        else:
            abort(404)
        return send_file(BytesIO(documentos.generar_csv(cabecera, filas)), mimetype="text/csv",
                         as_attachment=True, download_name=f"mantenimiento-{informe}.csv", max_age=0)

    return app
