"""Generación local de cotizaciones, pedidos y OT SEGCAL con identidad visual del agente."""
from datetime import datetime
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


VERDE = colors.HexColor("#176b3a")
VERDE_OSCURO = colors.HexColor("#104c2b")
VERDE_CLARO = colors.HexColor("#eef7f0")
AMARILLO = colors.HexColor("#f2c51c")
GRIS = colors.HexColor("#515c55")
BORDE = colors.HexColor("#dce5de")
RAIZ = Path(__file__).resolve().parent.parent
LOGO = RAIZ / "app" / "static" / "logo-segcal.jpg"


def _limpio(valor):
    return escape(str(valor or "—")).replace("\n", "<br/>")


def _fecha(valor):
    try:
        return datetime.fromisoformat(valor).strftime("%d/%m/%Y")
    except (TypeError, ValueError):
        return "—"


def _soles(valor):
    try:
        return f"S/ {float(valor):,.2f}"
    except (TypeError, ValueError):
        return "S/ 0.00"


def _estado(valor):
    return {
        "VIGENTE": "Vigente", "VENCIDA": "Vencida", "SUPERSEDIDA": "Reemplazada",
        "CONVERTIDA": "Convertida en pedido", "EXPIRADA": "Expirada",
        "EN_VALIDACION": "En validación", "ACEPTADO": "Aceptado",
        "ALTERNATIVA_PENDIENTE": "En revisión", "ALTERNATIVA_PROPUESTA": "Alternativa por responder",
        "ACEPTADO_PARCIAL": "Aceptado parcialmente", "RECHAZADO": "Rechazado", "CANCELADO": "Cancelado",
    }.get(valor, valor or "—")


def _estilos():
    base = getSampleStyleSheet()
    return {
        "titulo": ParagraphStyle("SegcalTitulo", parent=base["Title"], fontName="Helvetica-Bold",
                                  fontSize=17, leading=20, textColor=VERDE_OSCURO, alignment=TA_RIGHT),
        "subtitulo": ParagraphStyle("SegcalSubtitulo", parent=base["Normal"], fontName="Helvetica",
                                     fontSize=9, leading=12, textColor=GRIS, alignment=TA_RIGHT),
        "seccion": ParagraphStyle("SegcalSeccion", parent=base["Heading2"], fontName="Helvetica-Bold",
                                  fontSize=11, leading=14, textColor=VERDE_OSCURO, spaceBefore=7, spaceAfter=5),
        "normal": ParagraphStyle("SegcalNormal", parent=base["BodyText"], fontName="Helvetica",
                                  fontSize=9, leading=12, textColor=colors.HexColor("#252b27")),
        "pequeno": ParagraphStyle("SegcalPequeno", parent=base["BodyText"], fontName="Helvetica",
                                   fontSize=8, leading=10, textColor=GRIS),
        "derecha": ParagraphStyle("SegcalDerecha", parent=base["BodyText"], fontName="Helvetica",
                                   fontSize=9, leading=12, textColor=colors.HexColor("#252b27"), alignment=TA_RIGHT),
        "cabecera_tabla": ParagraphStyle("SegcalCabecera", parent=base["BodyText"], fontName="Helvetica-Bold",
                                          fontSize=8, leading=10, textColor=colors.white),
        "celda": ParagraphStyle("SegcalCelda", parent=base["BodyText"], fontName="Helvetica",
                                 fontSize=8, leading=10, textColor=colors.HexColor("#252b27")),
    }


def _parrafo(valor, estilo):
    return Paragraph(_limpio(valor), estilo)


def _cabecera(titulo, codigo, estilo):
    if LOGO.is_file():
        logo = Image(str(LOGO), width=42 * mm, height=17 * mm, kind="proportional")
    else:
        logo = Paragraph("<b>SEGCAL</b>", ParagraphStyle("LogoTexto", fontName="Helvetica-Bold", fontSize=18,
                                                           textColor=VERDE))
    derecha = [Paragraph(_limpio(titulo), estilo["titulo"]),
               Paragraph(_limpio(codigo), estilo["subtitulo"])]
    tabla = Table([[logo, derecha]], colWidths=[70 * mm, 110 * mm])
    tabla.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("ALIGN", (1, 0), (1, 0), "RIGHT"),
        ("LINEBELOW", (0, 0), (-1, -1), 2, AMARILLO), ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
    ]))
    return tabla


def _pie(canvas, doc):
    canvas.saveState()
    ancho, _ = A4
    canvas.setStrokeColor(BORDE)
    canvas.line(15 * mm, 17 * mm, ancho - 15 * mm, 17 * mm)
    canvas.setFont("Helvetica", 7.5)
    canvas.setFillColor(GRIS)
    canvas.drawString(15 * mm, 11 * mm, "SEGCAL · Documento generado desde el registro comercial")
    canvas.drawRightString(ancho - 15 * mm, 11 * mm, f"Página {doc.page}")
    canvas.restoreState()


def _datos_cliente(cliente, estilo):
    lineas = [
        [Paragraph("<b>Cliente</b>", estilo["normal"]), _parrafo(cliente.get("empresa"), estilo["normal"])],
        [Paragraph("<b>RUC</b>", estilo["normal"]), _parrafo(cliente.get("ruc"), estilo["normal"])],
        [Paragraph("<b>Representante</b>", estilo["normal"]), _parrafo(cliente.get("representante"), estilo["normal"])],
        [Paragraph("<b>Dirección</b>", estilo["normal"]), _parrafo(cliente.get("direccion"), estilo["normal"])],
    ]
    tabla = Table(lineas, colWidths=[32 * mm, 148 * mm])
    tabla.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"), ("BACKGROUND", (0, 0), (0, -1), VERDE_CLARO),
        ("BOX", (0, 0), (-1, -1), .5, BORDE), ("INNERGRID", (0, 0), (-1, -1), .35, BORDE),
        ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    return tabla


def _tabla_lineas(lineas, estilo, precios=True):
    if precios:
        encabezados = ["Producto", "Cantidad", "Precio unit.", "Subtotal"]
        anchos = [83 * mm, 18 * mm, 36 * mm, 36 * mm]
    else:
        encabezados = ["Producto", "Cantidad", "Unidad"]
        anchos = [110 * mm, 25 * mm, 38 * mm]
    datos = [[Paragraph(_limpio(x), estilo["cabecera_tabla"]) for x in encabezados]]
    for linea in lineas:
        producto = (f"<b>{_limpio(linea.get('codigo_fuente') or linea.get('sku') or '')}</b><br/>"
                    f"{_limpio(linea.get('descripcion'))}"
                    f"{(' · ' + _limpio(linea.get('talla'))) if linea.get('talla') else ''}")
        fila = [Paragraph(producto, estilo["celda"]), _parrafo(linea.get("cantidad"), estilo["celda"])]
        if precios:
            fila.extend([_parrafo(_soles(linea.get("precio_unitario")), estilo["derecha"]),
                         _parrafo(_soles(linea.get("subtotal")), estilo["derecha"])])
        else:
            fila.append(_parrafo(linea.get("unidad") or "Unidad", estilo["celda"]))
        datos.append(fila)
    tabla = Table(datos, colWidths=anchos, repeatRows=1, hAlign="LEFT")
    tabla.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), VERDE), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, VERDE_CLARO]),
        ("GRID", (0, 0), (-1, -1), .35, BORDE), ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6), ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))
    return tabla


def _totales(cot, estilo):
    filas = [[_parrafo("Subtotal", estilo["normal"]), _parrafo(_soles(cot.get("subtotal")), estilo["derecha"])]]
    if cot.get("descuento_pct"):
        filas.append([_parrafo(f"Descuento aprobado ({cot['descuento_pct']} %)", estilo["normal"]),
                      _parrafo("Aplicado en cotización", estilo["derecha"])])
    filas.append([Paragraph("<b>Total · sin IGV</b>", estilo["normal"]),
                  Paragraph(f"<b>{_soles(cot.get('total'))}</b>", estilo["derecha"])])
    tabla = Table(filas, colWidths=[130 * mm, 50 * mm], hAlign="RIGHT")
    tabla.setStyle(TableStyle([
        ("LINEABOVE", (0, -1), (-1, -1), 1.1, VERDE), ("TOPPADDING", (0, -1), (-1, -1), 7),
        ("BOTTOMPADDING", (0, -1), (-1, -1), 7), ("BACKGROUND", (0, -1), (-1, -1), VERDE_CLARO),
        ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7),
    ]))
    return tabla


def _renderizar(titulo, codigo, cliente, contenido):
    salida = BytesIO()
    estilo = _estilos()
    doc = SimpleDocTemplate(salida, pagesize=A4, rightMargin=15 * mm, leftMargin=15 * mm,
                            topMargin=13 * mm, bottomMargin=23 * mm,
                            title=f"{titulo} {codigo}", author="SEGCAL")
    historia = [_cabecera(titulo, codigo, estilo), Spacer(1, 7 * mm),
                Paragraph("Datos del cliente", estilo["seccion"]), _datos_cliente(cliente, estilo)]
    historia.extend(contenido(estilo))
    doc.build(historia, onFirstPage=_pie, onLaterPages=_pie)
    return salida.getvalue()


def cotizacion_pdf(cotizacion, cliente):
    def contenido(estilo):
        lineas = [dict(linea) | {"unidad": "Unidad"} for linea in cotizacion.get("lineas", [])]
        return [Spacer(1, 5 * mm),
                Paragraph("Detalle de productos", estilo["seccion"]), _tabla_lineas(lineas, estilo),
                Spacer(1, 5 * mm), _totales(cotizacion, estilo), Spacer(1, 4 * mm),
                _parrafo(f"Estado: {_estado(cotizacion.get('estado'))}", estilo["normal"]),
                _parrafo(f"Creada: {_fecha(cotizacion.get('creado'))} · Vigente hasta: {_fecha(cotizacion.get('vigente_hasta'))}", estilo["normal"]),
                _parrafo("Condición de pago: Crédito aprobado" if cotizacion.get("condicion_pago") == "credito" else "Condición de pago: Contado", estilo["normal"]),
                Spacer(1, 3 * mm), _parrafo("Precios expresados en soles, sin IGV. La cotización no reserva stock ni establece una fecha de entrega.", estilo["pequeno"])]
    return _renderizar("COTIZACIÓN SEGCAL", cotizacion.get("codigo", ""), cliente, contenido)


def pedido_pdf(pedido, cotizacion, cliente):
    precio_por_sku = {linea["sku"]: linea for linea in cotizacion.get("lineas", [])}
    lineas = []
    for linea in pedido.get("lineas", []):
        precio = precio_por_sku.get(linea["sku"], {})
        lineas.append(dict(linea) | {"precio_unitario": precio.get("precio_unitario", 0),
                                    "subtotal": float(precio.get("precio_unitario", 0)) * int(linea.get("cantidad", 0))})

    def contenido(estilo):
        return [Spacer(1, 3 * mm),
                _parrafo(f"Pedido SEGCAL: {pedido.get('codigo')}", estilo["normal"]),
                _parrafo(f"OT/OC del cliente: {pedido.get('oc_ref')}", estilo["normal"]),
                _parrafo(f"Cotización de origen: {pedido.get('cotizacion_codigo')}", estilo["normal"]),
                _parrafo(f"Estado: {_estado(pedido.get('estado'))} · Pago: {pedido.get('medio_pago')}", estilo["normal"]),
                Paragraph("Detalle del pedido", estilo["seccion"]), _tabla_lineas(lineas, estilo),
                Spacer(1, 5 * mm), _totales(cotizacion, estilo),
                _parrafo(f"Registrado: {_fecha(pedido.get('creado'))} · Actualizado: {_fecha(pedido.get('actualizado'))}", estilo["pequeno"]),
                Spacer(1, 3 * mm), _parrafo("Precios expresados en soles, sin IGV. La entrega se coordina con el equipo SEGCAL; este documento no fija una fecha.", estilo["pequeno"])]
    return _renderizar("PEDIDO SEGCAL", pedido.get("codigo", ""), cliente, contenido)


def _tabla_ot_logistica(lineas, cotizacion, estilo):
    precios = {fila["sku"]: fila for fila in (cotizacion or {}).get("lineas", [])}
    cabecera = ParagraphStyle("SegcalOTCabecera", parent=estilo["celda"], fontName="Helvetica-Bold",
                              fontSize=7.5, leading=9, textColor=VERDE_OSCURO)
    celda = ParagraphStyle("SegcalOTCelda", parent=estilo["celda"], fontSize=7.5, leading=9)
    derecha = ParagraphStyle("SegcalOTDerecha", parent=estilo["derecha"], fontSize=7.5, leading=9)
    titulos = ["Código", "Descripción", "Cantidad", "Unidad", "Precio unit. (S/)", "Importe (S/)"]
    datos = [[Paragraph(t, cabecera) for t in titulos]]
    for linea in lineas or []:
        sku = str(linea.get("sku") or "")
        codigo = str(linea.get("codigo_fuente") or sku)
        if sku and codigo != sku:
            codigo = f"{codigo}<br/><font size='6'>SKU {sku}</font>"
        descripcion = _limpio(linea.get("descripcion"))
        talla = linea.get("talla")
        if talla and str(talla).lower() not in descripcion.lower():
            descripcion += f" · talla {_limpio(talla)}"
        cantidad = linea.get("cantidad", 0)
        precio = precios.get(sku, {}).get("precio_unitario")
        try:
            importe = float(precio) * float(cantidad) if precio is not None else None
        except (TypeError, ValueError):
            importe = None
        datos.append([
            Paragraph(_limpio(codigo), celda), Paragraph(descripcion, celda),
            Paragraph(_limpio(cantidad), derecha), Paragraph(_limpio(linea.get("unidad") or "—"), celda),
            Paragraph(_soles(precio) if precio is not None else "Por confirmar", derecha),
            Paragraph(_soles(importe) if importe is not None else "—", derecha),
        ])
    tabla = Table(datos, colWidths=[24*mm, 62*mm, 18*mm, 19*mm, 29*mm, 28*mm], repeatRows=1)
    tabla.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), AMARILLO), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, VERDE_CLARO]),
        ("GRID", (0, 0), (-1, -1), .35, BORDE), ("ALIGN", (2, 1), (-1, -1), "RIGHT"),
        ("LEFTPADDING", (0, 0), (-1, -1), 5), ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    return tabla


def ot_segcal_pdf(pedido, cliente, cotizacion=None):
    referencia = str(pedido.get("oc_ref") or "").strip()
    if referencia and not referencia.upper().startswith("OC"):
        referencia = f"OC {referencia}"
    referencia = referencia or "No consignada"
    estimacion = pedido.get("estimacion_entrega") or {}
    fecha_desde = estimacion.get("fecha_desde")
    fecha_hasta = estimacion.get("fecha_hasta")
    if fecha_desde and fecha_hasta and str(fecha_desde) != str(fecha_hasta):
        entrega = f"{_fecha(fecha_desde)} al {_fecha(fecha_hasta)} (estimada)"
    elif fecha_desde:
        entrega = f"{_fecha(fecha_desde)} (estimada)"
    else:
        entrega = "Por coordinar; completar al importar en Logística"

    def contenido(estilo):
        metadatos = [
            [Paragraph("<b>Pedido SEGCAL</b>", estilo["normal"]), _parrafo(pedido.get("codigo"), estilo["normal"]),
             Paragraph("<b>OC del cliente</b>", estilo["normal"]), _parrafo(referencia, estilo["normal"])],
            [Paragraph("<b>Fecha de emisión</b>", estilo["normal"]), _parrafo(_fecha(pedido.get("creado")), estilo["normal"]),
             Paragraph("<b>Entrega estimada</b>", estilo["normal"]), _parrafo(entrega, estilo["normal"])],
            [Paragraph("<b>Cotización origen</b>", estilo["normal"]), _parrafo(pedido.get("cotizacion_codigo"), estilo["normal"]),
             Paragraph("<b>Estado</b>", estilo["normal"]), _parrafo(_estado(pedido.get("estado")), estilo["normal"])],
        ]
        tabla_meta = Table(metadatos, colWidths=[31*mm, 52*mm, 31*mm, 66*mm])
        tabla_meta.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (0, -1), VERDE_CLARO), ("BACKGROUND", (2, 0), (2, -1), VERDE_CLARO),
            ("BOX", (0, 0), (-1, -1), .5, BORDE), ("INNERGRID", (0, 0), (-1, -1), .35, BORDE),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6), ("TOPPADDING", (0, 0), (-1, -1), 6),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ]))
        aviso_enlace = ("La referencia de OC permite vincular este pedido automáticamente en Logística. "
                        "Cárguelo como OC solo si esa referencia aún no existe allí.")
        if not pedido.get("id_orden_logistica"):
            aviso_enlace = ("La referencia de OC no tiene un formato numérico reconocible para Logística. "
                            "Revise el ID ORDEN durante la importación.")
        nota = Table([[Paragraph("<b>Documento interno de SEGCAL para registro operativo</b><br/>"
                                 "Las cantidades son las solicitadas; no representan existencias. "
                                 "Los precios provienen de la cotización y se muestran sin IGV.<br/>" +
                                 _limpio(aviso_enlace), estilo["pequeno"])]], colWidths=[180*mm])
        nota.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), VERDE_CLARO), ("BOX", (0, 0), (-1, -1), .6, VERDE),
            ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ]))
        return [Spacer(1, 3*mm), Paragraph("Datos para Logística", estilo["seccion"]), tabla_meta,
                Spacer(1, 5*mm), _parrafo("Proveedor: SEGCAL S.A.C.", estilo["normal"]),
                Paragraph("Detalle de productos solicitados", estilo["seccion"]),
                _tabla_ot_logistica(pedido.get("lineas", []), cotizacion, estilo),
                Spacer(1, 5*mm), nota]
    return _renderizar("ORDEN DE TRABAJO SEGCAL", pedido.get("codigo", ""), cliente, contenido)
