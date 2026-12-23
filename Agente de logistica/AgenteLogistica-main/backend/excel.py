"""Arma los Excel con el diseño común de los bloc de prompts.

Arial 10 · encabezado #1F4E78 con texto blanco en negrita · bordes finos grises ·
encabezado fijo · autofiltro · notas en cursiva tamaño 9 · dudosos en amarillo.
"""
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from . import reglas

FUENTE = Font(name="Arial", size=10)
FUENTE_B = Font(name="Arial", size=10, bold=True)
ENCABEZADO = Font(name="Arial", size=10, bold=True, color="FFFFFF")
RELLENO_ENC = PatternFill("solid", fgColor="1F4E78")
AMARILLO = PatternFill("solid", fgColor="FFFF00")
_lado = Side(style="thin", color="BFBFBF")
BORDE = Border(left=_lado, right=_lado, top=_lado, bottom=_lado)
NOTA = Font(name="Arial", size=9, italic=True)


def _encabezado(ws, fila, columnas):
    for j, c in enumerate(columnas, 1):
        cel = ws.cell(row=fila, column=j, value=c)
        cel.font, cel.fill, cel.border = ENCABEZADO, RELLENO_ENC, BORDE
        cel.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)


def _ajustar(ws, anchos):
    for j, a in enumerate(anchos, 1):
        ws.column_dimensions[get_column_letter(j)].width = a


def _bytes(wb):
    b = BytesIO()
    wb.save(b)
    return b.getvalue()


def _celda(ws, fila, col, valor, marca=False, formato=None, texto=False, ajustar=False):
    c = ws.cell(row=fila, column=col, value=valor)
    c.font, c.border = FUENTE, BORDE
    c.alignment = Alignment(vertical="top", wrap_text=ajustar)
    if texto:
        c.number_format = "@"          # texto: no pierde ceros iniciales
    elif formato:
        c.number_format = formato
    if marca:
        c.fill = AMARILLO
    return c


def excel_oc(d: dict) -> bytes:
    """Hoja «Orden de Compra» según PROMPT_OC del grupo."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Orden de Compra"
    cols = ["ID ORDEN", "CLIENTE RUC", "NOMBRE CLIENTE", "ID PRODUCTO", "CANTIDAD", "UNIDAD",
            "DESCRIPCIÓN PRODUCTO", "PRECIO X UNIDAD", "PRECIO TOTAL", "FECHA ORDEN", "FECHA ENTREGA"]
    _encabezado(ws, 1, cols)
    cab = set(d.get("dudosos", []))
    for i, it in enumerate(d["items"], 2):
        dud = set(it.get("dudosos", []))
        _celda(ws, i, 1, d["id_orden"], "id_orden" in cab or "numero_oc" in cab, texto=True)
        _celda(ws, i, 2, d.get("cliente_ruc"), "cliente_ruc" in cab, texto=True)
        _celda(ws, i, 3, d.get("cliente_nombre"), "cliente_nombre" in cab)
        _celda(ws, i, 4, it["id_producto"], "id_producto" in dud, texto=True)
        _celda(ws, i, 5, int(round(float(it["cantidad"]))), "cantidad" in dud, formato="0")
        _celda(ws, i, 6, it.get("unidad"), "unidad" in dud)
        _celda(ws, i, 7, it["descripcion"], "descripcion" in dud, ajustar=True)
        _celda(ws, i, 8, float(it.get("precio") or 0), "precio" in dud, formato="#,##0.0000")
        _celda(ws, i, 9, f"=ROUND(E{i}*H{i},2)", formato="#,##0.00")
        _celda(ws, i, 10, reglas.a_fecha(d.get("fecha_orden")), "fecha_orden" in cab, formato="DD/MM/YYYY")
        _celda(ws, i, 11, reglas.a_fecha(d.get("fecha_entrega")), "fecha_entrega" in cab, formato="DD/MM/YYYY")
    ult = len(d["items"]) + 1
    r = ult + 2                       # una fila de separación
    for etiqueta, formula in (("SUBTOTAL", f"=SUM(I2:I{ult})"), ("IGV 18%", f"=ROUND(I{r}*0.18,2)"), ("TOTAL", f"=I{r}+I{r+1}")):
        e = ws.cell(row=r, column=7, value=etiqueta)
        e.font, e.alignment = FUENTE_B, Alignment(horizontal="right")
        c = ws.cell(row=r, column=9, value=formula)
        c.font, c.number_format = FUENTE_B, "#,##0.00"
        r += 1
    r += 1
    prov = f"Proveedor: {d.get('proveedor_nombre') or '—'} · RUC {d.get('proveedor_ruc') or '—'}."
    prov += " Precios " + ("SIN IGV." if d.get("precios_sin_igv", True) else "CON IGV.")
    ti = d.get("totales_impresos") or {}
    notas = [prov]
    if any(ti.values()):
        notas.append(f"Totales impresos en la orden: subtotal {float(ti.get('subtotal') or 0):,.2f} · IGV {float(ti.get('igv') or 0):,.2f} · total {float(ti.get('total') or 0):,.2f}.")
    notas += list(d.get("avisos", []))
    notas.append("Celdas en amarillo: datos dudosos o no legibles; verificar contra la orden original.")
    for n in notas:
        ws.cell(row=r, column=1, value=n).font = NOTA
        r += 1
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:K{ult}"
    _ajustar(ws, [15, 14, 32, 14, 10, 9, 70, 16, 14, 13, 13])
    return _bytes(wb)


def excel_guia(d: dict) -> bytes:
    """Hoja «Guía de Remisión» según PROMPT_GUIA del grupo."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Guía de Remisión"
    leyenda = "GUÍA INTERNA - NO REEMPLAZA LA GUÍA DE REMISIÓN OFICIAL DE SMARTCLIC"
    if d.get("origen") == "manual":
        ws.merge_cells("A1:I1")
        ws["A1"] = leyenda
        ws["A1"].font = Font(name="Arial", size=12, bold=True, color="FFFFFF")
        ws["A1"].fill = PatternFill("solid", fgColor="A6362B")
        ws["A1"].alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.row_dimensions[1].height = 32
    cols = ["ID GUIA", "ID ORDEN", "CLIENTE RUC", "NOMBRE CLIENTE", "ID PRODUCTO", "CANTIDAD", "UNIDAD",
            "DESCRIPCIÓN PRODUCTO", "FECHA ENTREGA"]
    fila_enc = 3 if d.get("origen") == "manual" else 1
    _encabezado(ws, fila_enc, cols)
    meta = [("FECHA DE TRASLADO", d.get("fecha_traslado")), ("PLACA", d.get("placa")), ("CONDUCTOR", d.get("conductor"))]
    if d.get("origen") == "manual":
        for i, (etiqueta, valor) in enumerate(meta, 1):
            ws.cell(row=2, column=i * 3 - 2, value=etiqueta).font = FUENTE_B
            ws.cell(row=2, column=i * 3 - 1, value=str(valor or "—")).font = FUENTE
    cab = set(d.get("dudosos", []))
    fila_inicio = fila_enc + 1
    for i, it in enumerate(d["items"], fila_inicio):
        dud = set(it.get("dudosos", []))
        _celda(ws, i, 1, d["id_guia"], "id_guia" in cab, texto=True)
        _celda(ws, i, 2, d.get("id_orden"), "id_orden" in cab, texto=True)
        _celda(ws, i, 3, d.get("cliente_ruc"), "cliente_ruc" in cab, texto=True)
        _celda(ws, i, 4, d.get("cliente_nombre"), "cliente_nombre" in cab)
        _celda(ws, i, 5, it["id_producto"], "id_producto" in dud, texto=True)
        _celda(ws, i, 6, int(round(float(it["cantidad"]))), "cantidad" in dud, formato="0")
        _celda(ws, i, 7, it.get("unidad"), "unidad" in dud)
        _celda(ws, i, 8, it["descripcion"], "descripcion" in dud, ajustar=True)
        _celda(ws, i, 9, reglas.a_fecha(d.get("fecha_traslado")), "fecha_traslado" in cab, formato="DD/MM/YYYY")
    ult = len(d["items"]) + fila_enc
    r = ult + 2
    notas = [
        f"Remitente: {d.get('remitente_nombre') or '—'} · RUC {d.get('remitente_ruc') or '—'}.",
        f"Observaciones: {d.get('observaciones') or '—'}",
        "FECHA ENTREGA = fecha de inicio de traslado.",
        "Celdas en amarillo: datos dudosos, no legibles o sin número de OC único; verificar contra la guía original.",
    ]
    for n in notas:
        ws.cell(row=r, column=1, value=n).font = NOTA
        r += 1
    ws.freeze_panes = f"A{fila_enc + 1}"
    ws.auto_filter.ref = f"A{fila_enc}:I{ult}"
    _ajustar(ws, [17, 15, 14, 32, 14, 10, 10, 65, 14])
    return _bytes(wb)


def excel_contingencia(pedidos: list, ahora) -> bytes:
    """Lista de contingencia: pedidos pendientes por fecha, con columnas en blanco para anotar a mano."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Contingencia"
    ws["A1"] = "LISTA DE CONTINGENCIA – SEGCAL Logística"
    ws["A1"].font = Font(name="Arial", size=12, bold=True)
    ws["A2"] = f"Datos hasta: {ahora.strftime('%d/%m/%Y %H:%M')} (no incluye nada posterior). Lo despachado a mano debe registrarse luego en SmartClic."
    ws["A2"].font = NOTA
    cols = ["FECHA ENTREGA", "OC", "CLIENTE", "ARTÍCULO", "PEDIDO", "DESPACHADO", "SALDO", "GUÍAS EMITIDAS",
            "HORA DE SALIDA", "N° GUÍA MANUAL", "OBSERVACIONES"]
    _encabezado(ws, 4, cols)
    fila = 5
    for p in sorted(pedidos, key=lambda x: (x["fecha_vigente"], x["id_orden"])):
        guias = ", ".join(g["id_guia"] for g in p["guias"]) or "—"
        for s in p["saldo"]:
            vals = [p["fecha_vigente"], p["id_orden"], p["cliente_nombre"], f"{s['id_producto']} {s['descripcion']}",
                    s["pedido"], s["despachado"], s["saldo"], guias, "", "", ""]
            for j, v in enumerate(vals, 1):
                c = ws.cell(row=fila, column=j, value=v)
                c.font, c.border = FUENTE, BORDE
                if j == 1:
                    c.number_format = "DD/MM/YYYY"
            fila += 1
    ws.freeze_panes = "A5"
    ws.auto_filter.ref = f"A4:K{max(fila - 1, 5)}"
    _ajustar(ws, [13, 14, 30, 48, 9, 11, 9, 22, 14, 16, 28])
    return _bytes(wb)
