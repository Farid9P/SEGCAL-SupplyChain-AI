"""Carga catálogo, inventario, proveedores, mapa producto→proveedor e historial de compras.

Uso (desde la raíz del repo):
    python -m db.seed                       # lee datos_prueba/
    python -m db.seed --reset               # vacía las tablas antes de cargar
    python -m db.seed --ejemplo             # genera y carga un MINI conjunto de ejemplo (no es de SEGCAL)
    docker compose run --rm app python -m db.seed

Detecta los archivos por nombre (catalogo / inventario / proveedores / supuestos) y las columnas por
palabras clave, tolerando tildes, mayúsculas y filas de notas arriba de la tabla. Si algo no calza,
el script dice qué columnas encontró para que lo ajustes (ver COLUMNAS al inicio).
"""
import argparse
import re
import sys
from datetime import timedelta
from pathlib import Path

import pandas as pd

from backend import config
from backend.basedatos import anotar, conexion, iniciar
from backend.reglas import a_fecha, normalizar

RAIZ = Path(__file__).resolve().parent.parent

# Palabras clave (ya normalizadas: sin tildes, mayúsculas) para reconocer cada columna.
COLUMNAS = {
    "id": ["ID PRODUCTO", "ID", "CODIGO", "COD"],
    "descripcion": ["DESCRIPCION", "PRODUCTO", "ARTICULO"],
    "categoria": ["CATEGORIA", "FAMILIA", "LINEA"],
    "stock_actual": ["STOCK ACTUAL", "ACTUAL", "STOCK"],
    "stock_minimo": ["STOCK MINIMO", "MINIMO"],
    "ruc": ["RUC"],
    "nombre": ["NOMBRE", "PROVEEDOR", "RAZON"],
    "plazo": ["TIEMPO DE ENTREGA", "PLAZO", "DIAS"],
    "principal": ["PRINCIPAL"],
    "alterno": ["ALTERNO", "SECUNDARIO"],
    "rol": ["ROL"],
    "f_compra": ["FECHA COMPRA", "FECHA DE COMPRA", "FECHA PEDIDO", "COMPRA"],
    "f_prometida": ["FECHA PROMETIDA", "ENTREGA PROMETIDA", "PROMETIDA"],
    "f_recepcion": ["FECHA RECEPCION", "FECHA REAL", "RECEPCION", "FECHA ENTREGA REAL"],
    "plazo_prometido": ["PLAZO PROMETIDO"],
    "plazo_real": ["PLAZO REAL"],
    "cantidad": ["CANTIDAD", "CANT"],
    "proveedor": ["PROVEEDOR", "NOMBRE PROVEEDOR", "RUC PROVEEDOR"],
}


def buscar_col(df, clave, excluir=()):
    cols = {c: normalizar(c) for c in df.columns if c not in excluir}
    for patron in COLUMNAS[clave]:
        for c, n in cols.items():
            if n == patron:
                return c
        for c, n in cols.items():
            if re.search(rf"\b{re.escape(patron)}\b", n) and not (clave == "stock_actual" and "MINIMO" in n):
                return c
    return None


def _probar(lector):
    """Prueba varias filas como encabezado (hay archivos con notas arriba de la tabla)."""
    out = []
    for h in range(0, 6):
        try:
            out.append(lector(h))
        except (ValueError, IndexError, pd.errors.ParserError, pd.errors.EmptyDataError):
            break
    return out


def leer_hojas(ruta: Path):
    """Todas las hojas del archivo, cada una con varios intentos de fila de encabezado."""
    if ruta.suffix.lower() == ".csv":
        return {"csv": _probar(lambda h: pd.read_csv(ruta, header=h, dtype=str))}
    xl = pd.ExcelFile(ruta)
    return {hoja: _probar(lambda h, hoja=hoja: xl.parse(hoja, header=h, dtype=str)) for hoja in xl.sheet_names}


def tabla(ruta, claves, hoja_pref=None):
    """Devuelve (df, {clave: columna}) de la primera hoja/encabezado que contenga todas las claves."""
    for hoja, intentos in leer_hojas(ruta).items():
        if hoja_pref and hoja_pref not in normalizar(hoja):
            continue
        for df in intentos:
            cols = {k: buscar_col(df, k) for k in claves}
            if all(cols.values()):
                return df.dropna(how="all"), cols
    vistas = {h: [list(map(str, d.columns)) for d in ints[:1]] for h, ints in leer_hojas(ruta).items()}
    sys.exit(f"✖ No pude reconocer las columnas {claves} en {ruta.name}. Encontré: {vistas}\n"
             f"  Ajusta COLUMNAS en db/seed.py o renombra las columnas del archivo.")


def fecha_a_ts(x):
    """ISO (AAAA-MM-DD) tal cual; otros formatos se leen día/mes/año."""
    t = txt(x)
    return pd.to_datetime(t[:10]) if re.match(r"\d{4}-\d{2}-\d{2}", t) else pd.to_datetime(t, errors="coerce", dayfirst=True)


def num(x, defecto=0.0):
    try:
        return float(str(x).replace(",", "").strip())
    except ValueError:
        return defecto


def txt(x):
    return "" if x is None or str(x).lower() in ("nan", "none", "nat") else str(x).strip()


def archivo(carpeta: Path, *claves):
    for p in sorted(carpeta.glob("*")):
        n = normalizar(p.name)
        if p.suffix.lower() in (".xlsx", ".xls", ".csv") and any(k in n for k in claves):
            return p
    return None


def cargar(carpeta: Path, reset: bool):
    iniciar()
    cat, inv, prv, sup = (archivo(carpeta, "CATALOGO"), archivo(carpeta, "INVENTARIO"),
                          archivo(carpeta, "PROVEEDOR"), archivo(carpeta, "SUPUESTOS"))
    faltan = [n for n, a in (("catálogo", cat), ("inventario", inv), ("proveedores", prv)) if a is None]
    if faltan:
        sys.exit(f"✖ En {carpeta} faltan los archivos de: {', '.join(faltan)} (el nombre debe contener "
                 f"«catalogo», «inventario» y «proveedores»).")

    with conexion() as conn:
        if reset:
            conn.execute("TRUNCATE productos, inventario, producto_proveedor, proveedores, compras_proveedor RESTART IDENTITY CASCADE")

        # --- catálogo (clave: ID + descripción; los ID se repiten)
        df, c = tabla(cat, ["id", "descripcion"])
        cc = buscar_col(df, "categoria")
        n_cat = 0
        for _, r in df.iterrows():
            if txt(r[c["id"]]) and txt(r[c["descripcion"]]):
                conn.execute("INSERT INTO productos (id_producto, descripcion, categoria) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                             (txt(r[c["id"]]), txt(r[c["descripcion"]]), txt(r[cc]) if cc else None))
                n_cat += 1

        # --- inventario (foto de SmartClic con fecha de carga)
        df, c = tabla(inv, ["id", "descripcion", "stock_actual", "stock_minimo"])
        n_inv = 0
        for _, r in df.iterrows():
            if txt(r[c["id"]]) and txt(r[c["descripcion"]]):
                conn.execute(
                    """INSERT INTO inventario (id_producto, descripcion, stock_actual, stock_minimo, fecha_carga)
                       VALUES (%s,%s,%s,%s, now())
                       ON CONFLICT (id_producto, descripcion) DO UPDATE
                       SET stock_actual=EXCLUDED.stock_actual, stock_minimo=EXCLUDED.stock_minimo, fecha_carga=now()""",
                    (txt(r[c["id"]]), txt(r[c["descripcion"]]), num(r[c["stock_actual"]]),
                     num(r[c["stock_minimo"]]) if txt(r[c["stock_minimo"]]) else None))
                n_inv += 1

        # --- proveedores
        df, c = tabla(prv, ["ruc", "nombre", "plazo"])
        for _, r in df.iterrows():
            ruc = txt(r[c["ruc"]])
            if ruc.isdigit() and len(ruc) in (8, 11):   # ignora la fila «PROMEDIO» y las notas al pie
                conn.execute(
                    """INSERT INTO proveedores (ruc, nombre, plazo_dias) VALUES (%s,%s,%s)
                       ON CONFLICT (ruc) DO UPDATE SET nombre=EXCLUDED.nombre, plazo_dias=EXCLUDED.plazo_dias""",
                    (ruc, txt(r[c["nombre"]]), int(num(r[c["plazo"]]))))
        provs = conn.execute("SELECT ruc, nombre FROM proveedores").fetchall()
        n_prov = len(provs)

        def a_ruc(valor):
            v = txt(valor)
            if not v or v in ("-", "—"):
                return None
            if v.isdigit() and len(v) == 11:
                return v
            nv = normalizar(v)
            for p in provs:
                if normalizar(p["nombre"]) == nv or nv in normalizar(p["nombre"]) or normalizar(p["nombre"]) in nv:
                    return p["ruc"]
            return None

        n_map = n_comp = 0
        if not sup:   # no hay archivo de supuestos: se generan los datos sintéticos (semilla 703)
            from db import generar_supuestos
            prods = [(r["id_producto"], r["descripcion"]) for r in
                     conn.execute("SELECT id_producto, descripcion FROM productos ORDER BY 1, 2").fetchall()]
            lista = [{"ruc": p["ruc"], "nombre": p["nombre"], "plazo": p["plazo_dias"]}
                     for p in conn.execute("SELECT * FROM proveedores ORDER BY nombre").fetchall()]
            sup = generar_supuestos.generar(prods, lista, carpeta / "Supuestos_Abastecimiento_SEGCAL.xlsx")
        if sup:  # sintéticos (declarados como tales en el informe)
            n_map = _mapa(conn, sup, a_ruc)
            n_comp = _historial(conn, sup, a_ruc)

        if config.WHATSAPP_DESTINO and not conn.execute("SELECT 1 FROM destinatarios").fetchone():
            conn.execute("INSERT INTO destinatarios (nombre, telefono) VALUES ('Logística', %s)", (config.WHATSAPP_DESTINO,))
        anotar(conn, "seed", f"catalogo={n_cat} inventario={n_inv} proveedores={n_prov} mapa={n_map} compras={n_comp}")
    print(f"✔ Catálogo {n_cat} · Inventario {n_inv} · Proveedores {n_prov} · Mapa {n_map} · Compras (historial) {n_comp}")


def _mapa(conn, ruta, a_ruc) -> int:
    n = 0
    try:  # formato ancho: columnas «principal» y «alterno»
        df, c = tabla(ruta, ["id", "descripcion", "principal"], hoja_pref="MAPA")
    except SystemExit:
        try:
            df, c = tabla(ruta, ["id", "descripcion", "principal"])
        except SystemExit:
            print("⚠ No encontré la hoja del mapa producto→proveedor; se omite (revisa COLUMNAS).")
            return 0
    ca = buscar_col(df, "alterno")
    for _, r in df.iterrows():
        pid, desc = txt(r[c["id"]]), txt(r[c["descripcion"]])
        if not pid or not desc:
            continue
        for rol, col in (("principal", c["principal"]), ("alterno", ca)):
            ruc = a_ruc(r[col]) if col else None
            if ruc:
                conn.execute("INSERT INTO producto_proveedor (id_producto, descripcion, ruc_proveedor, rol) VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                             (pid, desc, ruc, rol))
                n += 1
    return n


def _historial(conn, ruta, a_ruc) -> int:
    for hoja_pref in ("HISTORIAL", "COMPRA", None):
        try:
            df, c = tabla(ruta, ["f_compra", "proveedor", "id", "descripcion", "cantidad"], hoja_pref=hoja_pref)
            break
        except SystemExit:
            df = None
    if df is None:
        print("⚠ No encontré la hoja de historial de compras; se omite (revisa COLUMNAS).")
        return 0
    cp, cr = buscar_col(df, "f_prometida"), buscar_col(df, "f_recepcion")
    pp, pr = buscar_col(df, "plazo_prometido"), buscar_col(df, "plazo_real")
    n = 0
    for _, r in df.iterrows():
        ruc = a_ruc(r[c["proveedor"]])
        v = fecha_a_ts(r[c["f_compra"]])
        fc = v.date() if pd.notna(v) else None
        if not ruc or not fc:
            continue

        def fecha(col_fecha, col_plazo):
            if col_fecha and txt(r[col_fecha]):
                v = fecha_a_ts(r[col_fecha])
                if pd.notna(v):
                    return v.date()
            if col_plazo and txt(r[col_plazo]):
                return fc + timedelta(days=int(num(r[col_plazo])))
            return None

        fp, fr = fecha(cp, pp), fecha(cr, pr)
        if not fp:
            continue
        conn.execute(
            """INSERT INTO compras_proveedor (fecha_compra, ruc_proveedor, id_producto, descripcion, cantidad, fecha_prometida, fecha_recepcion, sintetico)
               VALUES (%s,%s,%s,%s,%s,%s,%s,TRUE)""",
            (fc, ruc, txt(r[c["id"]]), txt(r[c["descripcion"]]), num(r[c["cantidad"]], 1), fp, fr))
        n += 1
    return n


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", default=str(RAIZ / "datos_prueba"))
    ap.add_argument("--reset", action="store_true")
    ap.add_argument("--ejemplo", action="store_true", help="genera y carga un mini conjunto de EJEMPLO")
    a = ap.parse_args()
    carpeta = Path(a.dir)
    if a.ejemplo:
        from db import ejemplo
        carpeta = ejemplo.generar(RAIZ / "datos_prueba" / "ejemplo")
    cargar(carpeta, a.reset or a.ejemplo)
    if a.ejemplo:
        from db import ejemplo
        with conexion() as conn:
            ejemplo.cargar_pedidos(conn)
        print("✔ Pedidos y guías de EJEMPLO cargados (OC 2393 a 2397).")
