"""Panel local de PC4. Opera exclusivamente sobre las bases del proyecto Compose."""
import csv
import json
import os
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime
from io import BytesIO, StringIO
from pathlib import Path
from threading import Lock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from flask import Flask, Response, abort, flash, redirect, render_template, request, session, url_for
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app import config, db, logistica_directa, motor_reglas as motor, seed


CASOS = {"normal": ("2026-910101", "cliente1@demo.pe", "GR-PC4-01"),
         "excepcion": ("2026-910102", "cliente2@demo.pe", "GR-PC4-02")}
SKU = "B86025321"
DESCRIPCION = "GUANTE NITRILO 18 PUL (LARGO)VERDE T8"
CANTIDAD = 10
def hoy():
    return datetime.now().date().isoformat()
FINANZAS = Path("/ensayo/finanzas.sqlite")
LOCK = Lock()
app = Flask(__name__)
app.secret_key = secrets.token_hex(32)
app.config["SESSION_COOKIE_NAME"] = "segcal_panel_pc4"


def pedido_del_caso(conn, cliente_id, orden):
    return conn.execute("SELECT id,codigo,estado,cotizacion_id,entrega_json FROM pedidos WHERE cliente_id=? AND oc_ref=?",
                        (cliente_id, orden)).fetchone()


def entrega_del_caso_por_confirmar(conn, cliente_id, orden):
    return conn.execute("SELECT 1 FROM entregas_por_confirmar WHERE cliente_id=? AND oc_ref=? AND pedido_id IS NULL",
                        (cliente_id, orden)).fetchone() is not None


def entrega_demo(cliente):
    return {"fecha": hoy(), "receptor": cliente["representante"] or "Recepción de prueba",
            "direccion": cliente["direccion"] or "Almacén de prueba", "ventana": "09:00 a 12:00"}


def preparar_cotizaciones(conn, caso, renovar_expirada=False):
    orden, email, _ = CASOS[caso]
    conn.execute("""CREATE TABLE IF NOT EXISTS demo_pc4 (
        caso TEXT PRIMARY KEY, anterior INTEGER NOT NULL, vigente INTEGER NOT NULL
    )""")
    original = conn.execute("""SELECT d.anterior,d.vigente,c.estado FROM demo_pc4 d
                             JOIN cotizaciones c ON c.id=d.vigente WHERE d.caso=?""", (caso,)).fetchone()
    cliente = conn.execute("""SELECT c.id,c.ruc,c.empresa,c.direccion,c.representante,c.telefono
                              FROM clientes c JOIN usuarios u ON u.id=c.usuario_id
                              WHERE u.email=?""", (email,)).fetchone()
    if original:
        pedido = pedido_del_caso(conn, cliente["id"], orden)
        if pedido:
            return cliente, original["anterior"], pedido["cotizacion_id"]
        if (not renovar_expirada or original["estado"] != "EXPIRADA"
                or entrega_del_caso_por_confirmar(conn, cliente["id"], orden)):
            return cliente, original["anterior"], original["vigente"]
    supervisor = conn.execute("SELECT id FROM usuarios WHERE email=?", (seed.TRABAJADOR_EMAIL,)).fetchone()["id"]
    conn.execute("UPDATE productos SET precio_lista=25, unidad='PAR' WHERE sku=?", (SKU,))
    conn.execute("""UPDATE stock SET fisico=MAX(fisico,40)
                    WHERE producto_id=(SELECT id FROM productos WHERE sku=?)""", (SKU,))
    items = [{"sku": SKU, "cantidad": CANTIDAD}]
    cot = motor.crear_cotizacion(conn, cliente["id"], items, datetime.now())
    solicitado = motor.solicitar_credito(conn, cliente["id"], cot["cotizacion_id"], 15, datetime.now())
    aprobado = motor.resolver_escalamiento(conn, solicitado["escalamiento_id"], supervisor,
                                           "APROBAR", params={"dias": 15}, ahora=datetime.now())
    anterior = aprobado["nueva_cotizacion_id"]
    conn.execute("UPDATE productos SET precio_lista=23 WHERE sku=?", (SKU,))
    vigente = motor.editar_cotizacion(conn, cliente["id"], anterior, items, datetime.now())["cotizacion_id"]
    conn.execute("""INSERT INTO demo_pc4 (caso,anterior,vigente) VALUES (?,?,?)
                 ON CONFLICT(caso) DO UPDATE SET anterior=excluded.anterior,vigente=excluded.vigente""",
                 (caso, anterior, vigente))
    return cliente, anterior, vigente


def consultar(base, ruta, datos=None, token=None, permitir_404=False):
    headers = {"Accept": "application/json"}
    if datos is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = Request(base + ruta, headers=headers,
                  data=json.dumps(datos).encode("utf-8") if datos is not None else None)
    try:
        with urlopen(req, timeout=5) as resp:
            return json.load(resp)
    except HTTPError as exc:
        if exc.code == 404 and permitir_404:
            return None
        if datos is not None:
            try:
                detalle = json.load(exc).get("detail")
            except (ValueError, AttributeError):
                detalle = None
            if isinstance(detalle, str):
                raise RuntimeError(f"El agente rechazó el registro: {detalle}") from None
        raise RuntimeError(f"El agente devolvió HTTP {exc.code}.") from None
    except OSError:
        raise RuntimeError("Un agente aún no responde. Comprueba los servicios y vuelve a intentar.") from None


def ultimo_escalamiento(conn, cliente_id, orden, cotizacion_id):
    filas = conn.execute("""SELECT id,tipo,estado,decision,evidencia FROM escalamientos
                           WHERE cliente_id=? AND cotizacion_id=? AND tipo='OC_NO_COINCIDE' ORDER BY id DESC""",
                         (cliente_id, cotizacion_id)).fetchall()
    for fila in filas:
        evidencia = json.loads(fila["evidencia"])
        if evidencia.get("oc_ref") == orden:
            return {"id": fila["id"], "estado": fila["estado"], "decision": fila["decision"], **evidencia}
    return None


def registrar_caso(conn, caso, precio_anterior):
    orden = CASOS[caso][0]
    cliente, anterior, vigente = preparar_cotizaciones(conn, caso, renovar_expirada=True)
    existe = pedido_del_caso(conn, cliente["id"], orden)
    if existe:
        if precio_anterior:
            raise RuntimeError("La OC ya fue corregida. El escalamiento original permanece visible.")
        if existe["estado"] != "ACEPTADO":
            raise RuntimeError(f"El pedido {existe['codigo']} está en estado {existe['estado']}. Revisa su estado en Comercial.")
        return cliente, existe["codigo"]
    if entrega_del_caso_por_confirmar(conn, cliente["id"], orden):
        raise RuntimeError("Esta OC está en espera de confirmación de entrega. Ábrela desde el perfil del cliente.")
    if precio_anterior and ultimo_escalamiento(conn, cliente["id"], orden, vigente):
        return cliente, None
    resultado = motor.registrar_oc(
        conn, cliente["id"], anterior if precio_anterior else vigente, orden,
        [{"sku": SKU, "cantidad": CANTIDAD, "precio_unitario": 25 if precio_anterior else 23}],
        datetime.now(), actor="demo:comercial", medio_pago="CREDITO_15",
        entrega=entrega_demo(cliente),
        entrega_confirmada=True,
    )
    if precio_anterior and resultado.get("motivo") == "OC_NO_COINCIDE":
        return cliente, None
    if not precio_anterior and resultado.get("estado") == "ACEPTADO":
        return cliente, resultado["codigo"]
    motivo = resultado.get("motivo") or resultado.get("estado") or "un resultado inesperado"
    raise RuntimeError(motor.MENSAJES_ENTREGA.get(motivo, f"Comercial devolvió {motivo}."))


def despachar(conn, caso, codigo):
    guia = CASOS[caso][2]
    url = config.SIE_LOGISTICA_URL
    logistica = logistica_directa.ClienteLogistica(url=url, mapa_path=config.SIE_LOGISTICA_MAPA_PATH)
    logistica_directa.sincronizar_pendientes(conn, logistica)
    envio = conn.execute("""SELECT i.estado FROM integraciones_logistica i JOIN pedidos p
                            ON i.referencia=CAST(p.id AS TEXT) WHERE i.tipo='PEDIDO' AND p.codigo=?""",
                         (codigo,)).fetchone()
    if not envio or envio["estado"] != "ENVIADO":
        raise RuntimeError("Comercial aún no completó el envío a Logística. Reintenta en 30 segundos.")
    preparado = consultar(url, "/api/despachos/preparar", {"oc": codigo})
    if preparado["guias"]:
        return
    if not preparado["items"] or any(i["cantidad_propuesta"] < i["saldo"] for i in preparado["items"]):
        raise RuntimeError("Stock insuficiente para el caso completo. Revisa el plan en Logística.")
    items = [{"id_producto": i["id_producto"], "descripcion": i["descripcion"], "cantidad": i["saldo"]}
             for i in preparado["items"] if i["saldo"] > 0]
    consultar(url, "/api/despachos/confirmar", {
        "oc": codigo, "id_guia": guia, "fecha_traslado": max(hoy(), preparado["fecha_orden"] or hoy()),
        "placa": "PC4DEMO", "conductor": "Transportista de prueba", "items": items,
    })


@app.get("/api/estado")
def estado():
    return {"servicio": "panel", "demo": "pc4"}


@app.get("/")
def panel():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    resultados = {}
    with LOCK, closing(db.conectar()) as conn:
        for caso, (orden, _, guia) in CASOS.items():
            cliente, anterior, vigente = preparar_cotizaciones(conn, caso)
            cot = conn.execute("SELECT numero,version,estado FROM cotizaciones WHERE id=?", (vigente,)).fetchone()
            pedido = pedido_del_caso(conn, cliente["id"], orden)
            entrega_pendiente = entrega_del_caso_por_confirmar(conn, cliente["id"], orden)
            factura = None
            if FINANZAS.exists():
                with closing(sqlite3.connect(FINANZAS)) as fin:
                    factura = fin.execute("SELECT folio,centavos FROM facturas WHERE orden=?", (orden,)).fetchone()
            entrega = json.loads(pedido["entrega_json"]) if pedido else entrega_demo(cliente)
            guias = []
            if pedido:
                try:
                    info = consultar(config.SIE_LOGISTICA_URL, "/api/despachos/preparar", {"oc": orden})
                    guias = info["guias"]
                    entrega["fecha"] = info.get("fecha_vigente") or entrega.get("fecha")
                except (RuntimeError, KeyError):
                    pass
            resultados[caso] = {
                "orden": orden, "guia": ", ".join(guias) or guia, "registrada": bool(guias), "cliente": cliente["id"],
                "cotizacion": f"{cot['numero']}-v{cot['version']}", "version": cot["version"],
                "escalamiento": ultimo_escalamiento(conn, cliente["id"], orden, vigente),
                "entrega_pendiente": entrega_pendiente,
                "entrega": entrega,
                "telefono": cliente["telefono"],
                "renovar_cotizacion": cot["estado"] == "EXPIRADA" and not pedido and not entrega_pendiente,
                "pedido": pedido,
                "factura": factura,
            }
    return render_template("panel.html", casos=resultados, publico=os.getenv("PC4_PUBLICO") == "1")


@app.post("/casos/<caso>")
def ejecutar(caso):
    if not secrets.compare_digest(request.form.get("csrf", "").encode(), session.get("csrf", "").encode()) or not session.get("csrf"):
        abort(400)
    if caso not in CASOS:
        abort(404)
    precio_anterior = caso == "excepcion" and request.form.get("accion") != "corregir"
    try:
        with LOCK, closing(db.conectar()) as conn:
            _, codigo = registrar_caso(conn, caso, precio_anterior)
            if codigo:
                despachar(conn, caso, codigo)
                expediente = consultar(os.environ.get("SIE_PC4_ORQUESTADOR_URL", "http://127.0.0.1:5011"),
                                       "/api/pc4/expedientes/" + CASOS[caso][0],
                                       token=os.environ.get("SIE_ORQUESTADOR_TOKEN"))
                verificacion = expediente["verificacion"]
                if verificacion["estado"] == "VERIFICADO":
                    flash(f"Orquestador: expediente de {codigo} verificado. En Finanzas, sincroniza y registra la conformidad.")
                else:
                    flash(f"Orquestador: revisión pendiente para {codigo}. " + " ".join(verificacion["motivos"]))
            else:
                flash("Comercial escaló la diferencia de precio a supervisión. La OC sigue sin pedido.")
    except RuntimeError as exc:
        flash(str(exc))
    return redirect(url_for("panel"))


@app.get("/muestras/<caso>.csv")
def muestra(caso):
    if caso not in CASOS:
        abort(404)
    orden = CASOS[caso][0]
    buffer = StringIO()
    w = csv.writer(buffer)
    w.writerow(["numero_oc", "fecha_orden", "fecha_entrega", "cliente_ruc", "nombre_cliente", "sku",
                "descripcion", "cantidad", "unidad", "precio_unitario"])
    w.writerow([int(orden.split("-")[1]), hoy(), hoy(), "", "Cliente sintético", SKU, DESCRIPCION, CANTIDAD, "PAR",
                25 if caso == "excepcion" else 23])
    return Response(buffer.getvalue(), content_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="OC-PC4-{caso}.csv"'})


@app.get("/muestras/<caso>/<tipo>.pdf")
def muestra_pdf(caso, tipo):
    if caso not in CASOS or tipo not in ("oc", "constancia"):
        abort(404)
    orden, email, guia = CASOS[caso]
    with closing(db.conectar()) as conn:
        cliente = conn.execute("""SELECT c.id,c.empresa,c.ruc,c.direccion,c.representante,c.telefono
                                  FROM clientes c JOIN usuarios u ON u.id=c.usuario_id
                                  WHERE u.email=? AND c.sintetico=1""", (email,)).fetchone()
        pedido = pedido_del_caso(conn, cliente["id"], orden) if cliente and tipo == "oc" else None
    if not cliente:
        abort(404)
    buffer = BytesIO()
    estilos = getSampleStyleSheet()
    numero_oc = int(orden.split("-")[1])
    portada = [Paragraph("SEGCAL - Documento sintético para PC4", estilos["Heading2"])]
    datos = [("Orden de compra", f"OC {numero_oc}"), ("Fecha", hoy()),
             ("Cliente", cliente["empresa"] or "Cliente sintético"), ("RUC de prueba", cliente["ruc"] or "Sin asignar")]
    articulo = Paragraph(DESCRIPCION, ParagraphStyle("Detalle", parent=estilos["BodyText"], fontSize=8.5, leading=10))
    detalle = [SKU, articulo, str(CANTIDAD), "PAR"]
    if tipo == "oc":
        precio = 25 if caso == "excepcion" else 23
        portada += [Paragraph("Orden de compra", estilos["Title"])]
        entrega = json.loads(pedido["entrega_json"]) if pedido else entrega_demo(cliente)
        datos += [("Fecha de entrega", entrega["fecha"]), ("Horario de recepción", entrega["ventana"]),
                  ("Recibe", entrega["receptor"]), ("Dirección de entrega", entrega["direccion"]),
                  ("Teléfono de prueba", cliente["telefono"] or "—"), ("Proveedor", "SEGCAL - Demo"),
                  ("Condición de pago", "Crédito a 15 días")]
        cabecera = ["Código", "Descripción", "Cantidad", "Unidad", "Precio unitario S/"]
        detalle.append(f"{precio:.2f}")
        pie = f"Total de prueba S/ {CANTIDAD * precio:.2f}. Impuestos omitidos para el ejercicio."
    else:
        portada += [Paragraph("Constancia de aceptación", estilos["Title"])]
        datos += [("Referencia de constancia", f"CONF-PC4-{numero_oc}"), ("Guía de remisión", guia),
                  ("Confirmante", "Recepción del cliente - Demo")]
        cabecera = ["Código", "Descripción", "Aceptado", "Unidad"]
        pie = "Recibido conforme. El cliente acepta la cantidad indicada en esta constancia sintética."
    ancho = [76, 186, 52, 43, 90] if tipo == "oc" else [76, 240, 62, 60]
    tabla = Table([cabecera, detalle], colWidths=ancho, hAlign="LEFT")
    tabla.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#dcece3")),
                               ("FONT", (0, 0), (-1, 0), "Helvetica-Bold"),
                               ("GRID", (0, 0), (-1, -1), .5, colors.HexColor("#9fb6aa")),
                               ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                               ("FONTSIZE", (0, 0), (-1, -1), 8.5)]))
    SimpleDocTemplate(buffer, pagesize=A4).build(portada + [Table(datos, hAlign="LEFT"), Spacer(1, 18),
                                                          tabla, Spacer(1, 18), Paragraph(pie, estilos["BodyText"])])
    return Response(buffer.getvalue(), content_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="PC4-{caso}-{tipo}.pdf"'})


@app.get("/seguimiento")
def seguimiento():
    from urllib.parse import urlencode
    clave = request.args.get("caso")
    ruta = "/api/pc4/seguimiento"
    if clave:
        ruta += "?" + urlencode({"caso":clave})
    try:
        vista = consultar(os.environ.get("SIE_PC4_ORQUESTADOR_URL", "http://127.0.0.1:5011"),
                          ruta, token=os.environ.get("SIE_ORQUESTADOR_TOKEN"), permitir_404=True)
    except (RuntimeError, ValueError):
        return render_template("seguimiento.html", v=None), 503, {"Cache-Control":"no-store"}
    return render_template("seguimiento.html", v=vista), 200 if vista is not None else 404, {"Cache-Control":"no-store"}
