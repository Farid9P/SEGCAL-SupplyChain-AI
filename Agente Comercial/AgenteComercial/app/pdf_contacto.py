"""Extracción opcional y limitada de datos de contacto desde PDF digital."""
from io import BytesIO
import re
import unicodedata

MAX_PDF_BYTES = 2 * 1024 * 1024
MAX_PAGINAS = 6
MAX_TEXTO = 30_000
EMAIL = re.compile(r"\b[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+\b")


def _normalizar(texto):
    return "".join(c for c in unicodedata.normalize("NFD", texto.lower())
                   if unicodedata.category(c) != "Mn")


def _valor_etiquetado(lineas, etiquetas):
    for linea in lineas:
        normal = _normalizar(linea.strip())
        m = re.match(rf"\s*(?:{etiquetas})\s*(?:n(?:ro|um)?\.?\s*)?[:#-]\s*(.+)$", normal, re.I)
        if m:
            original = linea.split(":", 1)[-1].strip() if ":" in linea else m.group(1).strip()
            return original[:200]
    return ""


def extraer_texto_pdf(contenido):
    """Lee texto seleccionable de un PDF breve. Nunca hace OCR ni guarda el archivo."""
    if not isinstance(contenido, bytes) or len(contenido) < 8 or len(contenido) > MAX_PDF_BYTES:
        return {"ok": False, "motivo": "TAMANO_INVALIDO"}
    if not contenido.startswith(b"%PDF-"):
        return {"ok": False, "motivo": "FORMATO_INVALIDO"}
    try:
        from pypdf import PdfReader
    except ImportError:
        return {"ok": False, "motivo": "LECTOR_NO_INSTALADO"}
    try:
        lector = PdfReader(BytesIO(contenido), strict=False)
        if getattr(lector, "is_encrypted", False):
            return {"ok": False, "motivo": "PDF_PROTEGIDO"}
        if len(lector.pages) > MAX_PAGINAS:
            return {"ok": False, "motivo": "DEMASIADAS_PAGINAS"}
        texto = "\n".join((pagina.extract_text() or "") for pagina in lector.pages)[:MAX_TEXTO]
    except Exception:  # PDF malformado o no compatible: la conversación sigue por texto.
        return {"ok": False, "motivo": "NO_LEIBLE"}
    if not texto.strip():
        return {"ok": False, "motivo": "SIN_TEXTO"}
    return {"ok": True, "motivo": "OK", "texto": texto, "paginas": len(lector.pages)}


def extraer_datos_contacto(contenido):
    """Devuelve campos detectables sin conservar el texto completo ni el archivo."""
    lectura = extraer_texto_pdf(contenido)
    if not lectura["ok"]:
        return {"ok": False, "motivo": lectura["motivo"]}
    texto = lectura["texto"]
    lineas = [linea.strip() for linea in texto.splitlines() if linea.strip()]
    datos = {}
    datos["empresa"] = _valor_etiquetado(lineas, r"(?:razon\s+social|empresa|cliente)")
    datos["ruc"] = _valor_etiquetado(lineas, r"ruc")
    datos["direccion"] = _valor_etiquetado(lineas, r"(?:direccion|domicilio\s+fiscal)")
    datos["telefono"] = _valor_etiquetado(lineas, r"(?:telefono|celular|movil)")
    datos["representante"] = _valor_etiquetado(lineas, r"(?:representante|contacto)")
    datos["correo"] = _valor_etiquetado(lineas, r"(?:correo|email|e-mail)")
    if not datos["correo"]:
        datos["correo"] = next((m.group(0) for l in lineas if (m := EMAIL.search(l))), "")
    datos["ruc"] = re.sub(r"\D", "", datos["ruc"])[:11]
    datos["telefono"] = datos["telefono"][:20]
    datos = {k: v.strip()[:200] for k, v in datos.items() if v.strip()}
    return {"ok": bool(datos), "motivo": "OK" if datos else "SIN_CAMPOS", "datos": datos}
