import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
from contextlib import closing
from datetime import date
from pathlib import Path
from urllib.parse import urlencode

from flask import Flask, abort, flash, g, redirect, render_template, request, send_file, session, url_for
from itsdangerous import BadSignature, URLSafeSerializer

import finanzas as f
import conciliacion as c
from demo import FuentesDemo
from factura_pdf import generar_factura_pdf


RAIZ = Path(__file__).resolve().parent
MAPA = RAIZ.parent / "Agente Comercial/AgenteComercial/data/mapa_productos_logistica.csv"


def telefono_whatsapp(valor):
    numero = re.sub(r"[\s()+-]", "", str(valor or ""))
    if re.fullmatch(r"9[0-9]{8}", numero):
        numero = "51" + numero
    return numero if re.fullmatch(r"[1-9][0-9]{9,14}", numero) else ""


def crear_app(ruta_db, fuentes, demo=False, mapa=MAPA, lector=None):
    app = Flask(__name__)
    if os.getenv("PC4_DETRAS_DE_PROXY") == "1":
        from werkzeug.middleware.proxy_fix import ProxyFix

        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=0, x_proto=0, x_prefix=1)
    app.config.update(SECRET_KEY=secrets.token_hex(32), SESSION_COOKIE_SAMESITE="Strict",
                      SESSION_COOKIE_NAME="segcal_finanzas",
                      MAX_CONTENT_LENGTH=5 * 1024 * 1024)
    f.inicializar(ruta_db)
    with closing(f.conectar(ruta_db)) as db:
        c.inicializar(db)
    equivalencias = f.cargar_mapa(mapa)
    firmas = URLSafeSerializer(app.secret_key, salt="constancia-pdf")

    @app.before_request
    def preparar():
        g.db = f.conectar(ruta_db)
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(24)
        if request.method == "POST" and not hmac.compare_digest(
            session["csrf"].encode(), request.form.get("csrf", "").encode()
        ):
            abort(400)

    @app.teardown_request
    def cerrar(error):
        if "db" in g:
            g.db.close()

    @app.template_filter("soles")
    def soles(valor):
        return "—" if valor is None else f"S/ {valor / 100:,.2f}"

    @app.get("/")
    @app.get("/pedidos/<orden>")
    def inicio(orden=None):
        expedientes = g.db.execute("""
            SELECT e.orden, f.folio,
                   GROUP_CONCAT(DISTINCT json_extract(e.payload, '$.id_guia')) AS guias,
                   MAX(json_extract(e.payload, '$.fecha_traslado')) AS ultimo_despacho
            FROM eventos AS e
            LEFT JOIN facturas AS f ON f.orden=e.orden
            GROUP BY e.orden, f.folio
            ORDER BY ultimo_despacho DESC, e.orden
        """).fetchall()
        if orden and not any(fila["orden"] == orden for fila in expedientes):
            abort(404)
        facturados = sum(fila["folio"] is not None for fila in expedientes)
        contexto = {"demo": demo, "expedientes": expedientes, "orden": orden, "facturados": facturados,
                    "por_facturar": len(expedientes) - facturados}
        if orden:
            factura = g.db.execute("SELECT * FROM facturas WHERE orden=?", (orden,)).fetchone()
            doc = f.obtener_documentos(g.db, fuentes, orden)
            conformidad = g.db.execute("SELECT * FROM conformidades WHERE orden=?", (orden,)).fetchone()
            resultado = json.loads(factura["evidencia"]) if factura else f.evaluar(doc, conformidad)
            registros = g.db.execute("SELECT * FROM bitacora WHERE orden=? ORDER BY id DESC", (orden,)).fetchall()
            pendiente = doc["importe"] if doc["guia"] and not factura else None
            telefono = ""
            if factura and os.getenv("PC4_PUBLICO") != "1":
                pedido = doc["pedido"] or {}
                if pedido.get("codigo") == resultado.get("pedido"):
                    telefono = telefono_whatsapp(pedido.get("cliente_telefono"))
            contexto.update(doc=doc, conformidad=conformidad, factura=factura, resultado=resultado,
                            saldo_factura=c.saldo_factura(g.db, factura) if factura else None,
                            registros=registros, pendiente=pendiente, telefono=telefono, aceptado=json.loads(
                                conformidad["cantidades"]) if conformidad else {})
        return render_template("inicio.html", **contexto)

    def factura_registrada(orden):
        factura = g.db.execute("SELECT * FROM facturas WHERE orden=?", (orden,)).fetchone()
        if factura is None:
            abort(404)
        return factura

    @app.get("/pedidos/<orden>/factura.pdf")
    def descargar_factura(orden):
        factura = factura_registrada(orden)
        datos = json.loads(factura["evidencia"])
        detalle = datos.get("detalle_factura")
        if detalle is None:
            doc = f.obtener_documentos(g.db, fuentes, orden)
            pedido = doc["pedido"] or {}
            if not doc["motivos"] and pedido.get("codigo") == datos.get("pedido"):
                detalle = f.detalle_factura(pedido)
        respuesta = send_file(generar_factura_pdf(factura, datos, detalle or {}), mimetype="application/pdf",
                              as_attachment=True, download_name=f"Factura-prueba-{factura['folio']}.pdf")
        respuesta.headers["Cache-Control"] = "private, no-store"
        return respuesta

    @app.post("/pedidos/<orden>/factura/whatsapp")
    def abrir_whatsapp(orden):
        factura = factura_registrada(orden)
        telefono = telefono_whatsapp(request.form.get("telefono"))
        if not telefono:
            flash("Revisa el número. Ingresa un celular peruano de 9 dígitos o el número con código de país.")
            return redirect(url_for("inicio", orden=orden), code=303)
        mensaje = f"Hola, te comparto la factura de prueba {factura['folio']} de la OC {orden}."
        return redirect(f"https://wa.me/{telefono}?{urlencode({'text': mensaje})}", code=303)

    @app.post("/pedidos/<orden>/leer-constancia")
    def leer_constancia(orden):
        if not g.db.execute("SELECT 1 FROM eventos WHERE orden=?", (orden,)).fetchone():
            abort(404)
        if g.db.execute("SELECT 1 FROM facturas WHERE orden=?", (orden,)).fetchone():
            flash("Este expediente ya tiene factura de prueba.")
            return redirect(url_for("inicio", orden=orden))
        documento = f.obtener_documentos(g.db, fuentes, orden)
        archivo = request.files.get("archivo")
        if not archivo or not archivo.filename.lower().endswith(".pdf") or documento["motivos"]:
            flash("Selecciona un PDF para un expediente verificado por el Orquestador.")
            return redirect(url_for("inicio", orden=orden))
        try:
            from sie_documentos import MAX_ARCHIVO, leer_documento
            datos = archivo.stream.read(MAX_ARCHIVO + 1)
            leido, proveedor = (lector or leer_documento)("constancia", archivo.filename, datos)
            propuesta = f.proponer_constancia(documento, leido, equivalencias)
        except (ImportError, ValueError) as exc:
            flash(str(exc) if isinstance(exc, ValueError) else "Instala el lector compartido de Integracion SIE.")
            return redirect(url_for("inicio", orden=orden))
        comprobante = firmas.dumps({"orden": orden, "guia": documento["guia"]["id_guia"],
                                    "sha256": hashlib.sha256(datos).hexdigest(), "proveedor": proveedor,
                                    "confianza": propuesta["confianza"]})
        return render_template("constancia.html", doc=documento, propuesta=propuesta,
                               comprobante=comprobante, proveedor=proveedor)

    @app.post("/sincronizar")
    def sincronizar():
        cantidad, avisos = f.sincronizar(g.db, fuentes)
        flash(f"{cantidad} despacho(s) nuevo(s).")
        for aviso in avisos:
            flash(aviso)
        return redirect(url_for("inicio"))

    @app.post("/pedidos/<orden>/decidir")
    def decidir(orden):
        accion = request.form.get("accion")
        actor = request.form.get("actor", "").strip()
        if accion not in {"conformidad", "evaluar", "facturar"} or not actor or len(actor) > 120:
            abort(400)
        if not g.db.execute("SELECT 1 FROM eventos WHERE orden=?", (orden,)).fetchone():
            abort(404)
        session["actor"] = actor
        doc = f.obtener_documentos(g.db, fuentes, orden)
        redirigir = redirect(url_for("inicio", orden=orden))
        with g.db as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM facturas WHERE orden=?", (orden,)).fetchone():
                flash("El pedido ya tiene una factura de prueba registrada.")
                return redirigir
            ids = [e["id_evento"] for e in db.execute(
                "SELECT id_evento FROM eventos WHERE orden=? ORDER BY id_evento", (orden,)
            )]
            if ids != doc["eventos"]:
                doc["motivos"].append("Cambió el conjunto de despachos. Repite la evaluación.")
            metadatos = None
            try:
                if accion == "conformidad":
                    if request.form.get("comprobante_pdf"):
                        try:
                            metadatos = firmas.loads(request.form["comprobante_pdf"])
                        except BadSignature as exc:
                            raise ValueError("Vuelve a leer la constancia en esta sesión.") from exc
                        guia = (doc["guia"] or {}).get("id_guia")
                        if (metadatos["orden"] != orden or metadatos["guia"] != guia
                                or request.form.get("orden_revisada", "").strip() != orden
                                or request.form.get("guia_revisada", "").strip() != guia
                                or request.form.get("conforme_expreso") != "si"):
                            raise ValueError("Confirma la orden, la guía y la aceptación expresa que constan en el PDF.")
                    guardar_conformidad(db, orden, doc, request.form)
                conformidad = db.execute("SELECT * FROM conformidades WHERE orden=?", (orden,)).fetchone()
                resultado = f.evaluar(doc, conformidad)
                if accion == "facturar" and resultado["estado"] == f.LISTO:
                    factura = f.validar_factura(request.form, doc)
                    if factura[1] < conformidad["fecha"]:
                        raise ValueError("La emisión de prueba debe ser igual o posterior a la conformidad.")
                    if db.execute("SELECT 1 FROM facturas WHERE folio=?", (factura[0],)).fetchone():
                        raise ValueError("Ese folio de factura ya está registrado.")
                    if c.folio_importado(db, factura[0]):
                        raise ValueError("Ese folio ya fue importado en cuentas por cobrar.")
                    resultado.update(estado=f.FACTURADO, factura=factura[0], vencimiento=factura[2])
                    dato = f.evidencia(doc, conformidad, resultado)
                    dato["detalle_factura"] = f.detalle_factura(doc["pedido"])
                    db.execute("INSERT INTO facturas VALUES (?,?,?,?,?,?)",
                               (orden, *factura, json.dumps(dato, ensure_ascii=False)))
                    c.trasladar_facturas(db)
                else:
                    dato = f.evidencia(doc, conformidad, resultado)
            except ValueError as exc:
                conformidad = db.execute("SELECT * FROM conformidades WHERE orden=?", (orden,)).fetchone()
                resultado = f.evaluar(doc, conformidad)
                resultado["estado"] = f.PENDIENTE
                resultado["motivos"].append(str(exc))
                dato = f.evidencia(doc, conformidad, resultado)
            if metadatos:
                dato["lectura_pdf"] = metadatos
            f.anotar(db, orden, actor, accion, dato)
        flash(dato["estado"] + (" · " + " ".join(dato["motivos"]) if dato["motivos"] else ""))
        return redirigir

    def render_conciliacion(cuadre=None, seleccionado=None):
        cuentas = c.documentos(g.db)
        banco = c.movimientos(g.db)
        resumen = {}
        for doc in cuentas:
            grupo = (doc["tipo"], doc["moneda"])
            resumen[grupo] = resumen.get(grupo, 0) + doc["saldo"]
        candidatos, exactos = [], []
        if seleccionado is not None:
            movimiento = next((b for b in banco if b["id"] == seleccionado and not b["documento_id"]), None)
            if movimiento is None:
                abort(404)
            candidatos = c.candidatos(movimiento, cuentas)
            exactos = c.coincidencias(movimiento, cuentas)
        else:
            movimiento = None
        return render_template("conciliacion.html", cuentas=cuentas, banco=banco, resumen=resumen,
                               movimiento=movimiento, candidatos=candidatos, exactos=exactos, cuadre=cuadre)

    @app.get("/conciliacion")
    def conciliacion():
        return render_conciliacion(seleccionado=request.args.get("movimiento", type=int))

    @app.post("/conciliacion/importar")
    def importar_auxiliar():
        archivo = request.files.get("archivo")
        if not archivo:
            abort(400)
        try:
            from sie_documentos import MAX_ARCHIVO, filas_tabla
            filas = filas_tabla(archivo.filename, archivo.stream.read(MAX_ARCHIVO + 1))
            with g.db as db:
                db.execute("BEGIN IMMEDIATE")
                nuevos = c.importar(db, request.form.get("tipo"), filas)
            flash(f"Importados: {nuevos}. Registros idénticos omitidos: {len(filas) - nuevos}.")
        except (ValueError, ImportError) as exc:
            flash(str(exc) if isinstance(exc, ValueError) else "Instala el lector compartido de Integracion SIE.")
        return redirect(url_for("conciliacion"))

    @app.post("/conciliacion/aplicar")
    def aplicar_movimiento():
        actor = request.form.get("actor", "").strip()
        motivo = request.form.get("motivo", "").strip()
        movimiento_id = request.form.get("movimiento_id", type=int)
        documento_id = request.form.get("documento_id", type=int)
        if not actor or len(actor) > 120 or len(motivo) > 500 or not movimiento_id or not documento_id:
            abort(400)
        session["actor"] = actor
        try:
            with g.db as db:
                db.execute("BEGIN IMMEDIATE")
                aplicado = c.aplicar(db, movimiento_id, documento_id, actor, motivo)
            flash("Movimiento conciliado." if aplicado else "El movimiento ya estaba conciliado.")
        except ValueError as exc:
            flash(str(exc))
            return redirect(url_for("conciliacion", movimiento=movimiento_id))
        return redirect(url_for("conciliacion"))

    @app.post("/conciliacion/cierre")
    def comprobar_cierre():
        try:
            cuadre = c.cierre(g.db, *(request.form.get(campo, "").strip() for campo in
                              ("cuenta", "moneda", "desde", "hasta", "apertura", "cierre")))
        except ValueError as exc:
            flash(str(exc))
            return redirect(url_for("conciliacion"))
        return render_conciliacion(cuadre=cuadre)

    return app


def guardar_conformidad(db, orden, doc, formulario):
    if not doc["pedido"] or not doc["guia"] or doc["motivos"]:
        raise ValueError("Se requiere un pedido y una guía válidos para registrar la conformidad.")
    referencia = formulario.get("referencia", "").strip()
    confirmante = formulario.get("confirmante", "").strip()
    if not referencia or not confirmante or max(len(referencia), len(confirmante)) > 120:
        raise ValueError("Indica una referencia de conformidad y quién la confirmó.")
    fecha = date.fromisoformat(formulario.get("fecha", "")).isoformat()
    cantidades = {f.normalizar(item["sku"]): str(f.decimal(formulario.get("cantidad_" + item["sku"], "")))
                  for item in doc["pedido"]["items"]}
    db.execute("""INSERT INTO conformidades VALUES (?,?,?,?,?,?)
                  ON CONFLICT(orden) DO UPDATE SET guia=excluded.guia, referencia=excluded.referencia,
                  fecha=excluded.fecha, confirmante=excluded.confirmante, cantidades=excluded.cantidades""",
               (orden, doc["guia"]["id_guia"], referencia, fecha, confirmante, json.dumps(cantidades)))


def main():
    parser = argparse.ArgumentParser(description="Agente de Finanzas para PC4")
    parser.add_argument("--demo", action="store_true", help="Utiliza dos pedidos sintéticos sin servicios externos.")
    parser.add_argument("--db", type=Path, help="Ruta a la base SQLite.")
    parser.add_argument("--puerto", type=int, default=5001, help="Puerto HTTP local.")
    parser.add_argument("--host", default="127.0.0.1", help="Interfaz HTTP.")
    args = parser.parse_args()
    ruta = args.db or RAIZ / ("finanzas-demo.sqlite" if args.demo else "finanzas-integrada.sqlite")
    mapa = os.environ.get("SIE_FINANZAS_MAPA", MAPA)
    if args.demo:
        fuentes = FuentesDemo(mapa)
    else:
        token = os.environ.get("SIE_ORQUESTADOR_TOKEN", "").strip()
        if not token:
            parser.error("Configura SIE_ORQUESTADOR_TOKEN para consultar el expediente.")
        fuentes = f.FuentesHTTP(os.environ.get("SIE_PC4_ORQUESTADOR_URL", "http://127.0.0.1:5011"), token)
    app = crear_app(ruta, fuentes, demo=args.demo, mapa=mapa)
    if args.demo:
        with closing(f.conectar(ruta)) as db:
            f.sincronizar(db, fuentes)
    app.run(host=args.host, port=args.puerto, debug=False)


if __name__ == "__main__":
    main()
