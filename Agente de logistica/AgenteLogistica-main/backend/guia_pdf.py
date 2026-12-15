"""Formato local para revisar un traslado de prueba."""
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


def renderizar(guia):
    salida = BytesIO()
    estilos = getSampleStyleSheet()

    def texto(valor):
        return Paragraph(escape(str(valor if valor not in ("", None) else "—")), estilos["BodyText"])

    datos = [("Folio", guia["id_guia"]), ("Pedido comercial", guia["pedido_comercial"]), ("OC vinculada", guia["oc_ref"]),
             ("Cliente", guia["cliente_nombre"]), ("RUC del cliente", guia["cliente_ruc"]),
             ("Fecha de traslado", guia["fecha_traslado"]),
             ("Estado", "Salida confirmada" if guia["despachada"] else "Pendiente de salida"),
             ("Placa", guia["placa"]), ("Conductor", guia["conductor"])]
    datos.extend(guia["datos_traslado"])
    cabecera = Table([[texto(k), texto(v)] for k, v in datos if v], colWidths=[140, 300], hAlign="LEFT")
    filas = [[texto(k) for k in ("Código", "Descripción", "Cantidad", "Unidad")]]
    for item in guia["items"]:
        filas.append([texto(item[k]) for k in ("id_producto", "descripcion", "cantidad", "unidad")])
    detalle = Table(filas, colWidths=[85, 240, 65, 50], repeatRows=1, hAlign="LEFT")
    detalle.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e3f2e9")),
                                ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    SimpleDocTemplate(salida, title="Guía de remisión de prueba").build([
        Paragraph("SEGCAL", estilos["Heading2"]), Paragraph("Guía de remisión de prueba", estilos["Heading1"]),
        texto("Documento interno de ensayo. La emisión oficial se gestiona en SmartClic."),
        Spacer(1, 12), cabecera, Spacer(1, 14), detalle,
    ])
    return salida.getvalue()
