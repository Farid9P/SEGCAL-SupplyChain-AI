"""Conciliación de extractos y auxiliares importados. Los importes son centavos."""
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import re

from finanzas import centavos


def inicializar(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS cuentas_pendientes (
            id INTEGER PRIMARY KEY, tipo TEXT NOT NULL CHECK (tipo IN ('CXC','CXP')),
            referencia TEXT NOT NULL, tercero TEXT NOT NULL, moneda TEXT NOT NULL, fecha TEXT NOT NULL,
            saldo_inicial INTEGER NOT NULL CHECK (saldo_inicial > 0),
            fuente TEXT NOT NULL, UNIQUE(tipo, referencia, tercero, moneda)
        );
        CREATE TABLE IF NOT EXISTS movimientos_banco (
            id INTEGER PRIMARY KEY, cuenta TEXT NOT NULL, movimiento TEXT NOT NULL, fecha TEXT NOT NULL,
            moneda TEXT NOT NULL, centavos INTEGER NOT NULL CHECK (centavos <> 0),
            referencia TEXT NOT NULL, tercero TEXT NOT NULL, UNIQUE(cuenta, moneda, movimiento)
        );
        CREATE TABLE IF NOT EXISTS aplicaciones_banco (
            movimiento_id INTEGER PRIMARY KEY REFERENCES movimientos_banco(id),
            documento_id INTEGER NOT NULL REFERENCES cuentas_pendientes(id),
            centavos INTEGER NOT NULL CHECK (centavos > 0), actor TEXT NOT NULL,
            fecha TEXT NOT NULL, motivo TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS aplicaciones_documento ON aplicaciones_banco(documento_id);
    """)
    trasladar_facturas(db)
    db.commit()


def trasladar_facturas(db):
    db.execute("""
        INSERT OR IGNORE INTO cuentas_pendientes(tipo,referencia,tercero,moneda,fecha,saldo_inicial,fuente)
        SELECT 'CXC', upper(folio), orden, 'PEN', emision, centavos, 'FINANZAS' FROM facturas
    """)


def folio_importado(db, folio):
    return db.execute("""SELECT 1 FROM cuentas_pendientes
                         WHERE tipo='CXC' AND moneda='PEN' AND referencia=? AND fuente='ARCHIVO'""",
                      (folio,)).fetchone()


def saldo_factura(db, factura):
    aplicado = db.execute("""
        SELECT COALESCE(SUM(a.centavos),0) FROM aplicaciones_banco a
        JOIN cuentas_pendientes d ON d.id=a.documento_id
        WHERE d.tipo='CXC' AND d.referencia=? AND d.tercero=? AND d.moneda='PEN' AND d.fuente='FINANZAS'
    """, (factura["folio"], factura["orden"])).fetchone()[0]
    return factura["centavos"] - aplicado


def _texto(valor, campo, requerido=True):
    dato = " ".join(valor.strip().upper().split())
    if len(dato) > 120 or (requerido and not dato):
        raise ValueError(f"Revisa el campo {campo}.")
    return dato


def _fecha(valor):
    try:
        return date.fromisoformat(valor).isoformat()
    except ValueError as exc:
        raise ValueError("Usa fechas AAAA-MM-DD.") from exc


def _moneda(valor):
    if not re.fullmatch("[A-Za-z]{3}", valor):
        raise ValueError("Usa un código de moneda de tres letras, como PEN o USD.")
    return valor.upper()


def importe_firmado(valor):
    try:
        numero = Decimal(valor.replace(",", "."))
    except InvalidOperation as exc:
        raise ValueError("Revisa el importe. Usa decimales sin separador de miles.") from exc
    if not numero.is_finite():
        raise ValueError("Revisa el importe.")
    return -centavos(abs(numero)) if numero < 0 else centavos(numero)


def importar(db, tipo, filas):
    if tipo not in ("banco", "CXC", "CXP"):
        raise ValueError("Selecciona el tipo de importación.")
    cabeceras = ({"cuenta", "id_movimiento", "fecha", "moneda", "importe", "referencia"} if tipo == "banco"
                 else {"referencia", "tercero", "fecha", "moneda", "saldo_pendiente"})
    if not cabeceras.issubset(filas[0]):
        raise ValueError("Faltan encabezados: " + ", ".join(sorted(cabeceras - set(filas[0]))))
    nuevos = 0
    for n, fila in enumerate(filas, start=2):
        try:
            moneda, fecha = _moneda(fila["moneda"]), _fecha(fila["fecha"])
            referencia = _texto(fila["referencia"], "referencia", requerido=tipo != "banco")
            tercero = _texto(fila.get("tercero", ""), "tercero", requerido=tipo != "banco")
            if tipo == "banco":
                cuenta = _texto(fila["cuenta"], "cuenta")
                movimiento = _texto(fila["id_movimiento"], "id_movimiento")
                monto = importe_firmado(fila["importe"])
                if not monto:
                    raise ValueError("El movimiento debe tener un importe distinto de cero.")
                valores = (cuenta, movimiento, fecha, moneda, monto, referencia, tercero)
                anterior = db.execute("""
                    SELECT cuenta,movimiento,fecha,moneda,centavos,referencia,tercero FROM movimientos_banco
                    WHERE cuenta=? AND moneda=? AND movimiento=?
                """, (cuenta, moneda, movimiento)).fetchone()
                sql = """INSERT INTO movimientos_banco(cuenta,movimiento,fecha,moneda,centavos,referencia,tercero)
                         VALUES (?,?,?,?,?,?,?)"""
            else:
                monto = importe_firmado(fila["saldo_pendiente"])
                if monto <= 0:
                    raise ValueError("El saldo pendiente debe ser mayor que cero.")
                if tipo == "CXC" and moneda == "PEN" and db.execute(
                    "SELECT 1 FROM facturas WHERE folio=?", (referencia,)
                ).fetchone():
                    raise ValueError("La factura de Finanzas ya está incluida en cuentas por cobrar.")
                valores = (tipo, referencia, tercero, moneda, fecha, monto, "ARCHIVO")
                anterior = db.execute("""
                    SELECT tipo,referencia,tercero,moneda,fecha,saldo_inicial,fuente FROM cuentas_pendientes
                    WHERE tipo=? AND referencia=? AND tercero=? AND moneda=?
                """, valores[:4]).fetchone()
                sql = """INSERT INTO cuentas_pendientes(tipo,referencia,tercero,moneda,fecha,saldo_inicial,fuente)
                         VALUES (?,?,?,?,?,?,?)"""
            if anterior is not None:
                if tuple(anterior) != valores:
                    raise ValueError("El registro ya existe con valores distintos.")
                continue
            db.execute(sql, valores)
            nuevos += 1
        except ValueError as exc:
            raise ValueError(f"Fila {n}: {exc}") from exc
    return nuevos


def documentos(db):
    return db.execute("""
        SELECT d.*, d.saldo_inicial - COALESCE(SUM(a.centavos),0) AS saldo
        FROM cuentas_pendientes d LEFT JOIN aplicaciones_banco a ON d.id=a.documento_id
        GROUP BY d.id ORDER BY d.tipo, d.fecha, d.id
    """).fetchall()


def movimientos(db):
    return db.execute("""
        SELECT b.*, a.documento_id, a.actor, a.motivo, d.referencia AS aplicado_a
        FROM movimientos_banco b LEFT JOIN aplicaciones_banco a ON b.id=a.movimiento_id
        LEFT JOIN cuentas_pendientes d ON d.id=a.documento_id
        ORDER BY b.fecha DESC, b.cuenta, b.id DESC
    """).fetchall()


def candidatos(movimiento, lista):
    tipo = "CXC" if movimiento["centavos"] > 0 else "CXP"
    importe = abs(movimiento["centavos"])
    return [d for d in lista if d["tipo"] == tipo and d["moneda"] == movimiento["moneda"]
            and d["fecha"] <= movimiento["fecha"] and d["saldo"] >= importe]


def coincidencias(movimiento, lista):
    return [d for d in candidatos(movimiento, lista)
            if movimiento["referencia"] and d["referencia"] == movimiento["referencia"]
            and (not movimiento["tercero"] or d["tercero"] == movimiento["tercero"])]


def aplicar(db, movimiento_id, documento_id, actor, motivo):
    movimiento = db.execute("SELECT * FROM movimientos_banco WHERE id=?", (movimiento_id,)).fetchone()
    if not movimiento:
        raise ValueError("El movimiento no existe.")
    anterior = db.execute("SELECT documento_id FROM aplicaciones_banco WHERE movimiento_id=?",
                          (movimiento_id,)).fetchone()
    if anterior:
        if anterior["documento_id"] != documento_id:
            raise ValueError("El movimiento ya se aplicó a otro documento.")
        return False
    lista = documentos(db)
    elegible = next((d for d in candidatos(movimiento, lista) if d["id"] == documento_id), None)
    if elegible is None:
        raise ValueError("Revisa el signo, la moneda, la fecha y el saldo disponible del documento.")
    exactos = coincidencias(movimiento, lista)
    if (len(exactos) != 1 or exactos[0]["id"] != documento_id) and not motivo:
        raise ValueError("Registra el motivo y la evidencia de la conciliación manual.")
    db.execute("""INSERT INTO aplicaciones_banco VALUES (?,?,?,?,?,?)""",
               (movimiento_id, documento_id, abs(movimiento["centavos"]), actor,
                datetime.now(timezone.utc).isoformat(timespec="seconds"), motivo or "Referencia única verificada"))
    return True


def cierre(db, cuenta, moneda, desde, hasta, apertura, cierre_banco):
    cuenta, moneda = _texto(cuenta, "cuenta"), _moneda(moneda)
    desde, hasta = _fecha(desde), _fecha(hasta)
    if desde > hasta:
        raise ValueError("Revisa el intervalo de fechas.")
    apertura, cierre_banco = importe_firmado(apertura), importe_firmado(cierre_banco)
    total, cantidad, pendientes = db.execute("""
        SELECT COALESCE(SUM(b.centavos),0), COUNT(*),
               COALESCE(SUM(CASE WHEN a.movimiento_id IS NULL THEN 1 ELSE 0 END),0)
        FROM movimientos_banco b LEFT JOIN aplicaciones_banco a ON a.movimiento_id=b.id
        WHERE b.cuenta=? AND b.moneda=? AND b.fecha BETWEEN ? AND ?
    """, (cuenta, moneda, desde, hasta)).fetchone()
    if not cantidad:
        raise ValueError("No hay movimientos importados para esa cuenta y periodo.")
    return {"cuenta": cuenta, "moneda": moneda, "estimado": apertura + total, "banco": cierre_banco,
            "diferencia": cierre_banco - apertura - total, "pendientes": pendientes}
