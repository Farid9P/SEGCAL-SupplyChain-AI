"""Representación descargable de una factura de ensayo registrada en PC4."""
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


def generar_factura_pdf(factura, evidencia, detalle):
    archivo = BytesIO()
    estilos = getSampleStyleSheet()

    def texto(valor):
        return Paragraph(escape(str(valor if valor is not None else "—")), estilos["BodyText"])

    contenido = [
        Paragraph("SEGCAL · PC4", estilos["Heading2"]),
        Paragraph("Factura de prueba", estilos["Heading1"]),
        texto("Documento de ensayo sin validez fiscal."),
        Spacer(1, 14),
    ]
    campos = [
        ("Folio", factura["folio"]),
        ("Cliente", detalle.get("cliente")),
        ("RUC", detalle.get("ruc")),
        ("OC", evidencia.get("oc_ref") or factura["orden"]),
        ("Pedido", evidencia.get("pedido")),
        ("Guía", ", ".join(evidencia.get("guias", []))),
        ("Condición de pago", (detalle.get("medio_pago") or "").replace("_", " ")),
        ("Fecha de emisión", factura["emision"]),
        ("Vencimiento", factura["vencimiento"]),
    ]
    entrega = detalle.get("entrega") or {}
    campos.extend((etiqueta, entrega.get(campo)) for etiqueta, campo in (
        ("Dirección de entrega", "direccion"), ("Recibe", "receptor"),
        ("Fecha de entrega", "fecha"), ("Horario de recepción", "ventana"),
    ))
    contenido.append(Table([[texto(etiqueta), texto(valor)] for etiqueta, valor in campos if valor],
                           colWidths=[140, 280], hAlign="LEFT"))
    lineas = detalle.get("items") or [
        {"sku": fila["sku"], "cantidad": fila["pedido"]} for fila in evidencia.get("cantidades", [])
    ]
    if lineas:
        filas = [[texto(cabecera) for cabecera in ("SKU", "Descripción", "Cantidad", "Unidad", "Precio unitario")]]
        for linea in lineas:
            precio = linea.get("precio_unitario")
            filas.append([texto(linea.get("sku")), texto(linea.get("descripcion")), texto(linea.get("cantidad")),
                          texto(linea.get("unidad")), texto(f"S/ {float(precio):,.2f}" if precio is not None else None)])
        tabla = Table(filas, colWidths=[85, 165, 55, 50, 85], hAlign="LEFT", repeatRows=1)
        tabla.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E3F2E9")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LINEBELOW", (0, 0), (-1, -1), .35, colors.HexColor("#ACC3B6")),
        ]))
        contenido.extend([Spacer(1, 14), tabla])
    importe = f"S/ {factura['centavos'] / 100:,.2f}"
    contenido.extend([Spacer(1, 12), Paragraph(f"Total de prueba {importe}", estilos["Heading2"])])
    SimpleDocTemplate(archivo, pagesize=A4, title=f"Factura de prueba {factura['folio']}").build(contenido)
    archivo.seek(0)
    return archivo
