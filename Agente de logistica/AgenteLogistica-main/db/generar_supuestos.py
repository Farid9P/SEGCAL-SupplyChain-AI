"""Genera los datos SINTÉTICOS de abastecimiento (Supuestos_Abastecimiento_SEGCAL.xlsx).

SEGCAL no tiene registro de qué surte cada proveedor ni de compras pasadas, así que se simulan y
se declaran como sintéticos (no se atribuyen a SEGCAL). Es determinista: semilla 703.

  Mapa      principal y alterno por producto, con reglas por palabra clave (borrador a revisar con SEGCAL)
  Historial 50 compras entre el 04/05 y el 07/08/2026 (45 entregadas y 5 abiertas; a la fecha de corte
            2 abiertas atrasadas y 3 en tránsito). Plazo real = prometido + variación de -1 a +3 días;
            PANZER y EL MINERO tienden a atrasarse.
"""
import random
import re
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from backend.reglas import normalizar

SEMILLA = 703
FECHA_CORTE = date(2026, 8, 10)          # ficticia; el agente real usa la fecha del sistema

# (palabras clave, principal, alterno) – se aplica la PRIMERA regla que calce.
# alterno = None  -> producto EXCLUSIVO (un solo proveedor, sin plan B)
REGLAS = [
    (["PANZER"], "PANZER", None),
    (["TERMOMETRO", "BALANZA", "PESA PATRON", "TEMPORIZADOR", "PROBETA"], "INSTRUMENTOS", None),
    (["GANCHO MINERO", "CORREA PORTA LAMPARA"], "EL MINERO", None),
    (["GUANTE"], "GUANTES&GUANTES", "EPP PERU TOTAL"),
    (["CLIP", "BRAZALETE", "ESCARPIN"], "KARINA", "SEGURIDAD INDUSTRIAL ANDINA"),
    (["QUITAPELUSA", "KIT INDICADOR", "ESCOBILLA", "ESCOBILLON", "RECOGEDOR", "JALADOR", "PROTECTOR SOLAR"],
     "QUIMICA Y LIMPIEZA", "KARINA"),
    (["BOTA"], "EPP PERU TOTAL", "EL MINERO"),
    (["CHALECO", "CASACA", "CORTAVIENTO", "GUARDAPOLVO", "OVEROL", "PANTALON", "MANDIL", "MANGA"],
     "EPP PERU TOTAL", "SEGURIDAD INDUSTRIAL ANDINA"),
    (["RESPIRADOR", "CARTUCHO", "FILTRO", "TAPONES", "AUDITIVA", "LENTE", "SOBRELENTE", "MICA", "CARETA"],
     "SEGURIDAD INDUSTRIAL ANDINA", "EPP PERU TOTAL"),
    (["CASCO", "BARBIQUEJO", "CASQUETE", "PORTALAMPARA", "RODILLERA"], "SEGURIDAD INDUSTRIAL ANDINA", "EL MINERO"),
    (["CAJA", "BALDE", "JARRA", "SANSON", "TACHO", "FRASCO", "COLADOR", "ENVASE", "CONTENEDOR", "RUEDAS", "TABLA", "GEL PACK"],
     "PLASTICOS DEL PACIFICO", "QUIMICA Y LIMPIEZA"),
    (["CINTA", "ADAPTADOR", "CARRETILLA", "CADENA", "ESCALERA", "SENALIZADOR", "RELOJ"],
     "FERRETERIA INDUSTRIAL", "KARINA"),
]
POR_DEFECTO = ("SEGURIDAD INDUSTRIAL ANDINA", "EPP PERU TOTAL")


def _proveedor(provs, clave):
    """Busca el proveedor por una parte de su nombre (normalizado)."""
    c = normalizar(clave)
    for p in provs:
        if c in normalizar(p["nombre"]):
            return p
    raise ValueError(f"No encuentro al proveedor «{clave}» en el archivo de proveedores")


def asignar(desc, provs):
    d = normalizar(desc)
    for claves, pri, alt in REGLAS:
        if any(re.search(rf"\b{re.escape(k)}", d) for k in claves):
            return _proveedor(provs, pri), (_proveedor(provs, alt) if alt else None), True
    return _proveedor(provs, POR_DEFECTO[0]), _proveedor(provs, POR_DEFECTO[1]), False


def generar(productos, provs, destino: Path) -> Path:
    """productos: [(id, descripcion)]; provs: [{ruc, nombre, plazo}]. Escribe el xlsx en `destino`."""
    rng = random.Random(SEMILLA)
    mapa, sin_regla = [], []
    for pid, desc in productos:
        pri, alt, calzo = asignar(desc, provs)
        if not calzo:
            sin_regla.append(desc)
        mapa.append({"id": pid, "desc": desc, "pri": pri, "alt": alt})

    def elegir_proveedor(m):
        return m["alt"] if (m["alt"] and rng.random() < 0.15) else m["pri"]

    def variacion(p):
        tarde = any(k in normalizar(p["nombre"]) for k in ("PANZER", "EL MINERO"))
        return rng.choice([0, 1, 2, 3, 3] if tarde else [-1, 0, 0, 0, 1, 1, 2, 3])

    compras = []
    inicio, fin = date(2026, 5, 4), date(2026, 8, 7)
    for _ in range(45):                                   # entregadas
        m = rng.choice(mapa)
        p = elegir_proveedor(m)
        real = max(p["plazo"] + variacion(p), 1)
        c = inicio + timedelta(days=rng.randint(0, (min(fin, FECHA_CORTE - timedelta(days=1 + real)) - inicio).days))
        compras.append((c, p, m, p["plazo"], c + timedelta(days=p["plazo"]), c + timedelta(days=real)))
    for _ in range(2):                                    # abiertas y atrasadas
        m = rng.choice(mapa)
        p = m["pri"]
        k = rng.randint(1, 4)
        c = FECHA_CORTE - timedelta(days=p["plazo"] + k)
        compras.append((c, p, m, p["plazo"], c + timedelta(days=p["plazo"]), None))
    for _ in range(3):                                    # abiertas en tránsito
        m = rng.choice(mapa)
        p = m["pri"]
        d = rng.randint(3, max(3, min(p["plazo"], 6)))
        c = FECHA_CORTE - timedelta(days=d)
        compras.append((c, p, m, p["plazo"], c + timedelta(days=p["plazo"]), None))
    compras.sort(key=lambda x: (x[0], x[2]["id"]))

    filas_map = [{
        "ID PRODUCTO": m["id"], "DESCRIPCIÓN PRODUCTO": m["desc"],
        "PROVEEDOR PRINCIPAL": m["pri"]["nombre"], "RUC PRINCIPAL": m["pri"]["ruc"],
        "PROVEEDOR ALTERNO": m["alt"]["nombre"] if m["alt"] else "", "RUC ALTERNO": m["alt"]["ruc"] if m["alt"] else "",
        "TIPO": "CON ALTERNO" if m["alt"] else "EXCLUSIVO"} for m in mapa]
    filas_his = [{
        "ID COMPRA": i, "FECHA COMPRA": c, "RUC PROVEEDOR": p["ruc"], "PROVEEDOR": p["nombre"], "ID PRODUCTO": m["id"],
        "DESCRIPCIÓN PRODUCTO": m["desc"], "CANTIDAD": rng.choice(range(10, 210, 10)), "PLAZO PROMETIDO (DÍAS)": pl,
        "FECHA PROMETIDA": fp, "FECHA RECEPCIÓN": fr, "ESTADO": "ENTREGADA" if fr else "ABIERTA"}
        for i, (c, p, m, pl, fp, fr) in enumerate(compras, 1)]
    notas = pd.DataFrame({"SUPUESTOS (DATOS SINTÉTICOS – NO SON DE SEGCAL)": [
        "Mapa producto→proveedor: regla por palabra clave según descripción y nombre del proveedor. Borrador para revisar con SEGCAL.",
        f"Historial: {len(filas_his)} compras entre el 04/05 y el 07/08/2026; plazo prometido = plazo del proveedor; plazo real = prometido −1 a +3 días.",
        "PANZER y EL MINERO tienden a atrasarse. A la fecha de corte quedan 2 abiertas atrasadas y 3 en tránsito.",
        f"Fecha de corte ficticia: {FECHA_CORTE:%d/%m/%Y}. Semilla: {SEMILLA} (reproduce el mismo historial)."]})
    destino.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(destino, datetime_format="DD/MM/YYYY", date_format="DD/MM/YYYY") as w:
        pd.DataFrame(filas_map).to_excel(w, sheet_name="Mapa", index=False)
        pd.DataFrame(filas_his).to_excel(w, sheet_name="Historial", index=False)
        notas.to_excel(w, sheet_name="Supuestos", index=False)
    excl = sum(1 for m in mapa if not m["alt"])
    print(f"✔ Supuestos sintéticos generados: {len(mapa)} productos ({excl} exclusivos, {len(mapa) - excl} con alterno), "
          f"{len(filas_his)} compras.")
    if sin_regla:
        print(f"ℹ {len(sin_regla)} productos sin regla de palabra clave usaron el proveedor por defecto: {sin_regla[:5]}…")
    return destino


if __name__ == "__main__":
    raise SystemExit("Se ejecuta desde el seed: python -m db.seed (genera el archivo si no existe).")
