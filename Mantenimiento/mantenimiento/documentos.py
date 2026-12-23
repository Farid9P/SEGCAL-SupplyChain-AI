"""Documentos descargables y validación de archivos que aporta el trabajador."""
import csv
from io import BytesIO, StringIO
from xml.sax.saxutils import escape

from PIL import Image, UnidentifiedImageError
from pypdf import PdfReader
from pypdf.errors import PdfReadError
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle
from werkzeug.utils import secure_filename

from .base import RAIZ, ahora
from .servicio import ESTADOS, MODALIDADES, TIPOS, ErrorRegla

MAX_ARCHIVO = 5 * 1024 * 1024
VERDE = colors.HexColor("#123b2a")
TINTA = colors.HexColor("#1c2b26")


def archivo_validado(carga):
    if not carga or not carga.filename:
        raise ErrorRegla("Selecciona un PDF, JPG o PNG.")
    nombre = secure_filename(carga.filename)
    extension = nombre.rpartition(".")[2].lower()
    contenido = carga.stream.read(MAX_ARCHIVO + 1)
    if not contenido or len(contenido) > MAX_ARCHIVO:
        raise ErrorRegla("El archivo debe pesar entre 1 byte y 5 MB.")
    if extension == "pdf":
        if not contenido.startswith(b"%PDF-"):
            raise ErrorRegla("El PDF no se pudo leer.")
        try:
            pdf = PdfReader(BytesIO(contenido))
            if pdf.is_encrypted or len(pdf.pages) < 1:
                raise ErrorRegla("Adjunta un PDF legible con al menos una página.")
        except (PdfReadError, ValueError, RecursionError) as error:
            raise ErrorRegla("El PDF no se pudo leer.") from error
        return nombre, "application/pdf", contenido
    formatos = {"jpg": ("JPEG", "image/jpeg"), "jpeg": ("JPEG", "image/jpeg"), "png": ("PNG", "image/png")}
    if extension not in formatos:
        raise ErrorRegla("Solo se admiten PDF, JPG o PNG.")
    try:
        with Image.open(BytesIO(contenido)) as imagen:
            formato, mime = formatos[extension]
            if imagen.format != formato or imagen.width * imagen.height > 20_000_000:
                raise ErrorRegla("Revisa el formato y tamaño de la imagen.")
            imagen.verify()
    except (OSError, UnidentifiedImageError, SyntaxError, Image.DecompressionBombError) as error:
        raise ErrorRegla("La imagen no se pudo leer.") from error
    return nombre, mime, contenido


def campos_documento(tipo, doc, servicio):
    if tipo == "ACTIVO":
        disponibilidad = servicio.disponibilidad(doc)
        filas = [("Nombre", doc["nombre"]), ("Tipo", TIPOS[doc["tipo"]]), ("Identificación", doc["identificacion"]),
                 ("Ubicación", doc["ubicacion"]), ("Modalidad", MODALIDADES[doc["modalidad"]]),
                 ("Responsable", doc["responsable"]), ("Fecha de alta", doc["fecha_alta"]),
                 ("Estado", ESTADOS[disponibilidad["estado"]])]
        if doc["tipo"] == "VEHICULO":
            filas.insert(3, ("Placa para Logística", doc["placa"]))
        if disponibilidad["capacidad"] is not None:
            filas.append(("Posiciones habilitadas", f"{disponibilidad['habilitadas']} de {disponibilidad['capacidad']}"))
        if doc["fecha_baja"]:
            filas += [("Fecha de baja", doc["fecha_baja"]), ("Motivo", doc["motivo_baja"]),
                      ("Responsable de la baja", doc["responsable_baja"])]
        return "Ficha de activo", filas
    activo = doc["activo"]
    filas = [("Activo", f"{activo['codigo']} · {activo['nombre']}"), ("Alcance", doc["nivel"] or "Todo el activo")]
    if tipo == "PM":
        return "Plan de mantenimiento", filas + [
            ("Trabajo o revisión", doc["tarea"]), ("Frecuencia", f"Cada {doc['frecuencia']} días"),
            ("Próxima revisión", doc["proxima"]), ("Responsable", doc["responsable"]),
            ("Estado", "Habilitado" if doc["habilitado"] else "En pausa"),
        ]
    if tipo == "AV":
        return "Ficha de avería", filas + [
            ("Descripción", doc["descripcion"]), ("Reporte", fecha_visible(doc["fecha"])),
            ("Reportada por", doc["responsable"]), ("Afecta disponibilidad", "Sí" if doc["afecta"] else "No"),
            ("Estado", "Resuelta" if doc["resuelta_en"] else "Abierta"), ("Resolución", doc["resuelta_en"]),
        ]
    origen = f"PM-{doc['plan_id']:04d}" if doc["plan_id"] else f"AV-{doc['averia_id']:04d}"
    return "Orden de mantenimiento", filas + [
        ("Origen", origen), ("Tipo", "Preventivo" if doc["plan_id"] else "Correctivo"),
        ("Trabajo o revisión", doc["tarea"]), ("Responsable programado", doc["responsable"]),
        ("Estado", ESTADOS[doc["estado"]]), ("Fecha programada", doc["programada"]),
        ("Retorno estimado", doc["estimada"]), ("Inicio", fecha_visible(doc["inicio"])),
        ("Trabajo realizado", doc["trabajo"]), ("Resultado", doc["resultado"]),
        ("Liberación confirmada por", doc["liberado_por"]), ("Fecha real de retorno", doc["retorno"]),
        ("Motivo de cancelación", doc["motivo_cancelacion"]),
    ]


def fecha_visible(valor):
    return str(valor).replace("T", " ")[:16] if valor else "—"


def generar_pdf(titulo, codigo, campos):
    salida = BytesIO()
    documento = SimpleDocTemplate(salida, pagesize=A4, leftMargin=21 * mm, rightMargin=21 * mm,
                                  topMargin=32 * mm, bottomMargin=23 * mm, title=f"{titulo} {codigo}",
                                  author="SEGCAL | Mantenimiento")
    base = ParagraphStyle("Cuerpo", fontName="Helvetica", fontSize=10, leading=15, textColor=TINTA)
    clave = ParagraphStyle("Etiqueta", parent=base, fontName="Helvetica-Bold", fontSize=9, textColor=VERDE)
    portada = ParagraphStyle("Título", parent=clave, fontSize=25, leading=30)
    logo = RAIZ / "mantenimiento" / "static" / "logo-segcal.jpg"

    def pagina(canvas, doc):
        ancho, alto = A4
        canvas.setFillColor(VERDE)
        canvas.rect(0, alto - 5 * mm, ancho, 5 * mm, fill=1, stroke=0)
        if logo.is_file():
            canvas.drawImage(str(logo), 21 * mm, alto - 24 * mm, width=24 * mm, height=13 * mm,
                             preserveAspectRatio=True, anchor="w")
        canvas.setFont("Helvetica-Bold", 9)
        canvas.drawRightString(ancho - 21 * mm, alto - 18 * mm, "SEGCAL  /  MANTENIMIENTO")
        canvas.setStrokeColor(colors.HexColor("#dce6df"))
        canvas.line(21 * mm, 17 * mm, ancho - 21 * mm, 17 * mm)
        canvas.setFont("Helvetica", 8)
        canvas.drawString(21 * mm, 12 * mm, f"Registro interno · {ahora().date().isoformat()}")
        canvas.drawRightString(ancho - 21 * mm, 12 * mm, f"Página {doc.page}")

    def parrafo(texto, estilo):
        return Paragraph(escape(str(texto if texto is not None else "—")).replace("\n", "<br/>"), estilo)

    filas = [(parrafo(etiqueta, clave), parrafo(valor, base)) for etiqueta, valor in campos]
    tabla = LongTable(filas, colWidths=[49 * mm, documento.width - 49 * mm], splitInRow=1)
    tabla.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"), ("ROWBACKGROUNDS", (0, 0), (-1, -1),
         [colors.HexColor("#eef4ef"), colors.white]), ("LEFTPADDING", (0, 0), (-1, -1), 11),
        ("RIGHTPADDING", (0, 0), (-1, -1), 10), ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    documento.build([parrafo(codigo, clave), Spacer(1, 2 * mm), parrafo(titulo, portada),
                     Spacer(1, 7 * mm), tabla], onFirstPage=pagina, onLaterPages=pagina)
    return salida.getvalue()


def generar_csv(cabecera, filas):
    salida = StringIO(newline="")
    escritor = csv.writer(salida, delimiter=";")
    escritor.writerow(cabecera)
    for fila in filas:
        valores = ["" if v is None else str(v) for v in fila]
        escritor.writerow(["'" + v if v.lstrip()[:1] in ("=", "+", "-", "@") or v[:1] in ("\t", "\r") else v
                           for v in valores])
    return salida.getvalue().encode("utf-8-sig")
