"""Mini conjunto de EJEMPLO (inventado, no es de SEGCAL) para probar el agente sin los archivos reales."""
from datetime import date
from pathlib import Path

import pandas as pd

PRODUCTOS = [
    ("1001", "CASCO DE SEGURIDAD BLANCO", 5, 20, "CASCOS"), ("1002", "CASCO DE SEGURIDAD AMARILLO", 0, 10, "CASCOS"),
    ("2001", "GUANTE DE CUERO T-M", 60, 30, "GUANTES"), ("2001", "GUANTE DE CUERO T-L", 8, 30, "GUANTES"),
    ("3001", "LENTE DE SEGURIDAD CLARO", 100, 40, "LENTES"), ("4001", "ZAPATO DIELECTRICO N42", 3, 12, "CALZADO"),
    ("5001", "CHALECO REFLECTIVO NARANJA", 50, 25, "ROPA"),
]
PROVEEDORES = [("20100000001", "PROTEC PERU SAC", 5), ("20100000002", "SEGURIMAX EIRL", 7), ("20100000003", "EL MINERO SAC", 10)]
MAPA = {"1001": ("PROTEC PERU SAC", "SEGURIMAX EIRL"), "1002": ("PROTEC PERU SAC", ""), "2001": ("SEGURIMAX EIRL", "EL MINERO SAC"),
        "3001": ("PROTEC PERU SAC", "SEGURIMAX EIRL"), "4001": ("EL MINERO SAC", ""), "5001": ("SEGURIMAX EIRL", "PROTEC PERU SAC")}


def generar(carpeta: Path) -> Path:
    carpeta.mkdir(parents=True, exist_ok=True)
    nota = ["EJEMPLO – datos ficticios para pruebas"]
    pd.DataFrame(PRODUCTOS, columns=["ID", "DESCRIPCION", "x", "y", "CATEGORIA"])[["ID", "DESCRIPCION", "CATEGORIA"]].to_excel(carpeta / "Catalogo_ejemplo.xlsx", index=False)
    pd.DataFrame(PRODUCTOS, columns=["ID", "DESCRIPCION", "STOCK ACTUAL", "STOCK MINIMO", "c"])[["ID", "DESCRIPCION", "STOCK ACTUAL", "STOCK MINIMO"]].to_excel(carpeta / "Inventario_ejemplo.xlsx", index=False)
    pd.DataFrame(PROVEEDORES, columns=["RUC", "NOMBRE", "PLAZO DIAS"]).to_excel(carpeta / "Proveedores_ejemplo.xlsx", index=False)
    mapa = [(p[0], p[1], *MAPA[p[0]]) for p in PRODUCTOS]
    historial = [("2026-07-20", "PROTEC PERU SAC", "1001", "CASCO DE SEGURIDAD BLANCO", 50, "2026-07-25", "2026-07-26"),
                 ("2026-07-22", "EL MINERO SAC", "4001", "ZAPATO DIELECTRICO N42", 24, "2026-08-01", "2026-08-05"),
                 ("2026-08-04", "SEGURIMAX EIRL", "2001", "GUANTE DE CUERO T-L", 100, "2026-08-11", None)]
    with pd.ExcelWriter(carpeta / "Supuestos_Abastecimiento_ejemplo.xlsx") as w:
        pd.DataFrame(mapa, columns=["ID", "DESCRIPCION", "PROVEEDOR PRINCIPAL", "PROVEEDOR ALTERNO"]).to_excel(w, sheet_name="Mapa", index=False)
        pd.DataFrame(historial, columns=["FECHA COMPRA", "PROVEEDOR", "ID", "DESCRIPCION", "CANTIDAD", "FECHA PROMETIDA", "FECHA RECEPCION"]).to_excel(w, sheet_name="Historial", index=False)
    return carpeta


def cargar_pedidos(conn):
    """OC y guías de ejemplo (con fecha de hoy simulada = 2026-08-10)."""
    pedidos = [
        ("2026-002393", "20555555551", "CONSTRUCTORA ANDINA SAC", date(2026, 8, 3), date(2026, 8, 11), [("1001", "CASCO DE SEGURIDAD BLANCO", 30), ("5001", "CHALECO REFLECTIVO NARANJA", 20)]),
        ("2026-002394", "20555555551", "CONSTRUCTORA ANDINA SAC", date(2026, 8, 4), date(2026, 8, 10), [("2001", "GUANTE DE CUERO T-L", 40)]),
        ("2026-002395", "20666666662", "MINERA DEL SUR SA", date(2026, 7, 30), date(2026, 8, 5), [("4001", "ZAPATO DIELECTRICO N42", 10)]),
        ("2026-002396", "20666666662", "MINERA DEL SUR SA", date(2026, 8, 1), date(2026, 8, 12), [("3001", "LENTE DE SEGURIDAD CLARO", 50), ("2001", "GUANTE DE CUERO T-M", 20)]),
        ("2026-002397", "20777777773", "INDUSTRIAS NORTE SAC", date(2026, 8, 2), date(2026, 8, 9), [("3001", "LENTE DE SEGURIDAD CLARO", 10)]),
    ]
    for id_o, ruc, nom, fo, fe, items in pedidos:
        cur = conn.execute("INSERT INTO pedidos VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", (id_o, ruc, nom, fo, fe))
        if cur.rowcount == 0:      # ya cargado: no duplicar líneas
            continue
        for pid, desc, cant in items:
            conn.execute("INSERT INTO pedido_items (id_orden, id_producto, descripcion, cantidad, unidad, precio) VALUES (%s,%s,%s,%s,'UND',10)", (id_o, pid, desc, cant))
    guias = [("T001-0001", "2026-002396", date(2026, 8, 8), "MINERA DEL SUR SA", "20666666662", [("3001", "LENTE DE SEGURIDAD CLARO", 50)]),
             ("T001-0002", "2026-002397", date(2026, 8, 9), "INDUSTRIAS NORTE SAC", "20777777773", [("3001", "LENTE DE SEGURIDAD CLARO", 10)])]
    for g, o, f, nom, ruc, items in guias:
        cur = conn.execute("INSERT INTO guias (id_guia,id_orden,fecha_traslado,cliente_ruc,cliente_nombre,placa,conductor) VALUES (%s,%s,%s,%s,%s,'ABC-123','JUAN PEREZ') ON CONFLICT DO NOTHING", (g, o, f, ruc, nom))
        if cur.rowcount == 0:
            continue
        for pid, desc, cant in items:
            conn.execute("INSERT INTO guia_items (id_guia,id_producto,descripcion,cantidad,unidad) VALUES (%s,%s,%s,%s,'UND')", (g, pid, desc, cant))
