"""Comprobaciones HTTP locales. No crea pedidos ni ejecuta operaciones de despacho."""
import argparse
import json
from urllib.request import build_opener, ProxyHandler

BASE = "http://127.0.0.1:15029"
http = build_opener(ProxyHandler({}))


def leer(ruta):
    with http.open(BASE + ruta, timeout=20) as respuesta:
        if respuesta.status != 200 or not respuesta.geturl().startswith(BASE + "/"):
            raise RuntimeError("Respuesta inesperada en " + ruta)
        return respuesta.read()


def comprobar(condicion, mensaje):
    if not condicion:
        raise RuntimeError("Revisar " + mensaje)
    print("OK", mensaje)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tras-ensayo", action="store_true",
                        help="Exige los resultados de la corrida completa histórica de la fase 4, fuera de los dos casos básicos")
    global BASE
    parser.add_argument("--puerto", type=int, default=15029)
    opciones = parser.parse_args()
    if not 1 <= opciones.puerto <= 65535:
        parser.error("Puerto fuera de rango")
    BASE = f"http://127.0.0.1:{opciones.puerto}"
    panel = leer("/")
    for ruta in ("/comercial/", "/logistica/", "/finanzas/", "/mantenimiento/", "/seguimiento"):
        comprobar(b"<html" in leer(ruta).lower(), ruta)
    flota = json.loads(leer("/logistica/api/flota"))
    comprobar(flota["conectado"] and {"PC4DEMO", "PC4RESP"} <=
              {v["placa"] for v in flota["vehiculos"]}, "Flota de Mantenimiento en Logística")
    if not opciones.tras_ensayo:
        return
    comprobar(b"GR-PC4-01" in panel and b"MAN-910102-1" in panel, "Guías reales del panel")
    stock = json.loads(leer("/logistica/api/tag/producto?producto=B86025321"))
    fila = stock["tablas"][0]["filas"][0]
    comprobar(fila[2] == 8 and fila[5] == 0, "Saldo físico 8 y sin compromisos")
    orden = "/finanzas/pedidos/2026-91010"
    expediente = leer(orden + "4")
    comprobar(all(valor in expediente for valor in
                  (b"MAN-910104-1", b"MAN-910104-2", b"VERIFICADO", b"460.00")),
              "Expediente de las dos guías")
    for n in ("1", "2", "4"):
        comprobar(leer(orden + n + "/factura.pdf").startswith(b"%PDF-"), "Factura de OC 2026-91010" + n)


if __name__ == "__main__":
    main()
