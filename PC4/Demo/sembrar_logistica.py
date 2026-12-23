"""Datos ficticios de la instancia aislada de la PC4 (Logística).

Carga, desde la carpeta datos/:
  * INVENTARIO_PRODUCTOS.xlsx            -> stock actual y mínimo de los 166 productos.
  * Supuestos_Abastecimiento_SEGCAL.xlsx -> proveedores, mapa producto->proveedor (principal/alterno) e historial de
                                            compras. Son datos SINTÉTICOS (declarados como tales en el informe).

Es idempotente: al reiniciar no pisa un stock que ya tuvo movimientos (despachos, recepciones) ni duplica el historial.
"""
import os
from datetime import date, datetime, timedelta
from pathlib import Path

import openpyxl

from backend import config
from backend.basedatos import conexion, iniciar

CARPETA = Path(os.getenv("DATOS_DEMO", "/demo/datos"))
EXCEL_INVENTARIO = CARPETA / "INVENTARIO_PRODUCTOS.xlsx"
EXCEL_SUPUESTOS = CARPETA / "Supuestos_Abastecimiento_SEGCAL.xlsx"
# Proveedores genéricos de versiones anteriores de la demo: se retiran al cargar los reales.
RUC_PROVEEDORES_ANTIGUOS = ("20000000101", "20000000102")
PRODUCTO_POR_DEFECTO = ("B86025321", "GUANTE NITRILO 18 PUL (LARGO)VERDE T8")


def _texto(v):
    return str(v).strip() if v is not None else ""


def _fecha(v):
    if isinstance(v, datetime):
        return v.date()
    return v if isinstance(v, date) else None


def leer_inventario(ruta):
    """(id, descripción, stock_actual, stock_mínimo) de las filas válidas; ignora notas y filas vacías."""
    hoja = openpyxl.load_workbook(ruta, data_only=True).worksheets[0]
    filas = []
    for idp, desc, actual, minimo, *_ in hoja.iter_rows(min_row=2, values_only=True):
        if not idp or not desc or not isinstance(actual, (int, float)):
            continue
        filas.append((_texto(idp), _texto(desc), float(actual),
                      float(minimo) if isinstance(minimo, (int, float)) else None))
    return filas


def leer_supuestos(ruta):
    """Devuelve (proveedores, mapa, compras, fecha_corte) desde el Excel de supuestos."""
    libro = openpyxl.load_workbook(ruta, data_only=True)
    proveedores = []   # (ruc, nombre, plazo)
    for ruc, nombre, plazo, *_ in libro["Proveedores"].iter_rows(min_row=2, values_only=True):
        ruc = _texto(ruc)
        if ruc.isdigit() and len(ruc) in (8, 11) and nombre and isinstance(plazo, (int, float)):
            proveedores.append((ruc, _texto(nombre), int(plazo)))
    ruc_de = {nombre: ruc for ruc, nombre, _ in proveedores}

    mapa = []          # (id, descripción, ruc, rol)
    for fila in libro["Mapa Producto-Proveedor"].iter_rows(min_row=2, values_only=True):
        idp, desc, _cat, _tipo, principal, _pp, alterno, *_ = fila
        if not idp or not desc:
            continue
        for rol, nombre in (("principal", principal), ("alterno", alterno)):
            if nombre and _texto(nombre) in ruc_de:
                mapa.append((_texto(idp), _texto(desc), ruc_de[_texto(nombre)], rol))

    compras = []       # (f_compra, ruc, id, desc, cantidad, f_prometida, f_recepcion)
    for fila in libro["Historial de Compras"].iter_rows(min_row=2, values_only=True):
        _idc, f_compra, ruc, _prov, idp, desc, cant, _plazo, f_prom, f_rec, *_ = fila
        if _fecha(f_compra) and _texto(ruc) and idp and isinstance(cant, (int, float)) and _fecha(f_prom):
            compras.append((_fecha(f_compra), _texto(ruc), _texto(idp), _texto(desc), float(cant),
                            _fecha(f_prom), _fecha(f_rec)))
    corte = None       # «FECHA DE CORTE DEL HISTORIAL»: la fecha que hace de «hoy» dentro del historial
    for etiqueta, valor, *_ in libro["Supuestos"].iter_rows(values_only=True):
        if _texto(etiqueta).upper().startswith("FECHA DE CORTE") and _fecha(valor):
            corte = _fecha(valor)
            break
    return proveedores, mapa, compras, corte


def cargar_inventario(db):
    inventario = leer_inventario(EXCEL_INVENTARIO) if EXCEL_INVENTARIO.exists() else [(*PRODUCTO_POR_DEFECTO, 40.0, 5.0)]
    for idp, desc, actual, minimo in inventario:
        db.execute("INSERT INTO productos(id_producto,descripcion,categoria) VALUES (%s,%s,NULL) "
                   "ON CONFLICT DO NOTHING", (idp, desc))
        db.execute(
            "INSERT INTO inventario(id_producto,descripcion,stock_actual,stock_minimo) VALUES (%s,%s,%s,%s) "
            "ON CONFLICT (id_producto,descripcion) DO UPDATE "
            "SET stock_actual=EXCLUDED.stock_actual, stock_minimo=EXCLUDED.stock_minimo "
            "WHERE NOT EXISTS (SELECT 1 FROM movimientos_inventario m "
            "                  WHERE m.id_producto=inventario.id_producto AND m.descripcion=inventario.descripcion)",
            (idp, desc, actual, minimo))
    return len(inventario)


def cargar_supuestos(db):
    if not EXCEL_SUPUESTOS.exists():
        # Sin el Excel: los dos proveedores genéricos de siempre para el producto de la demo.
        for ruc, nombre, plazo, rol in (("20000000101", "Suministros Demo", 2, "principal"),
                                        ("20000000102", "Distribuidora Demo", 4, "alterno")):
            db.execute("INSERT INTO proveedores(ruc,nombre,plazo_dias) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                       (ruc, nombre, plazo))
            db.execute("INSERT INTO producto_proveedor(id_producto,descripcion,ruc_proveedor,rol) "
                       "VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING", (*PRODUCTO_POR_DEFECTO, ruc, rol))
        return 0, 0, 0
    proveedores, mapa, compras, corte = leer_supuestos(EXCEL_SUPUESTOS)
    for ruc, nombre, plazo in proveedores:
        db.execute("INSERT INTO proveedores(ruc,nombre,plazo_dias) VALUES (%s,%s,%s) "
                   "ON CONFLICT (ruc) DO UPDATE SET nombre=EXCLUDED.nombre, plazo_dias=EXCLUDED.plazo_dias",
                   (ruc, nombre, plazo))
    # Retira los proveedores genéricos de la versión anterior (si no tienen compras).
    db.execute("DELETE FROM producto_proveedor WHERE ruc_proveedor = ANY(%s)", (list(RUC_PROVEEDORES_ANTIGUOS),))
    db.execute("DELETE FROM proveedores p WHERE p.ruc = ANY(%s) "
               "AND NOT EXISTS (SELECT 1 FROM compras_proveedor c WHERE c.ruc_proveedor=p.ruc)",
               (list(RUC_PROVEEDORES_ANTIGUOS),))
    for idp, desc, ruc, rol in mapa:
        db.execute("INSERT INTO productos(id_producto,descripcion,categoria) VALUES (%s,%s,NULL) ON CONFLICT DO NOTHING",
                   (idp, desc))
        db.execute("INSERT INTO producto_proveedor(id_producto,descripcion,ruc_proveedor,rol) VALUES (%s,%s,%s,%s) "
                   "ON CONFLICT (id_producto,descripcion,ruc_proveedor) DO UPDATE SET rol=EXCLUDED.rol",
                   (idp, desc, ruc, rol))
    n_compras = 0
    if compras and not db.execute("SELECT 1 FROM compras_proveedor WHERE sintetico LIMIT 1").fetchone():
        # El historial está fechado respecto de su fecha de corte; se desplaza para que «hoy» de la demo
        # conserve las mismas compras atrasadas y en tránsito.
        desfase = timedelta(days=(config.hoy() - corte).days) if corte else timedelta(0)
        for f_compra, ruc, idp, desc, cant, f_prom, f_rec in compras:
            db.execute("INSERT INTO compras_proveedor(fecha_compra,ruc_proveedor,id_producto,descripcion,cantidad,"
                       "fecha_prometida,fecha_recepcion,sintetico) VALUES (%s,%s,%s,%s,%s,%s,%s,TRUE)",
                       (f_compra + desfase, ruc, idp, desc, cant, f_prom + desfase, f_rec + desfase if f_rec else None))
            n_compras += 1
    return len(proveedores), len(mapa), n_compras


if __name__ == "__main__":
    iniciar()
    with conexion() as db:
        n_inv = cargar_inventario(db)
        n_prov, n_map, n_comp = cargar_supuestos(db)
    print(f"Datos de demo cargados: {n_inv} productos en inventario · {n_prov} proveedores · "
          f"{n_map} asignaciones producto-proveedor · {n_comp} compras (historial sintético)")
