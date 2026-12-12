"""Prepara los documentos sintéticos del ensayo integrado, en bases dedicadas."""
import argparse
import json
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path
from urllib.request import Request, urlopen

from demo import FuentesDemo, ORDENES


def preparar_comercial(ruta):
    raiz = Path(__file__).resolve().parent.parent / "Agente Comercial/AgenteComercial"
    sys.path.insert(0, str(raiz))
    from app import db, limpieza_demo, motor_reglas as motor, seed

    with ruta.open("xb"):
        pass  # Reserva una base nueva y evita tocar una base existente.
    with closing(db.conectar(str(ruta))) as conn:
        db.inicializar(conn)
        seed.sembrar(conn, modo="logistica_demo")
        limpieza_demo.aplicar_limpieza_ejemplos(conn)
        sku = "B86025321"
        with conn:
            producto = conn.execute("SELECT id FROM productos WHERE sku=?", (sku,)).fetchone()["id"]
            conn.execute("UPDATE productos SET precio_lista=25, unidad='PAR' WHERE id=?", (producto,))
            conn.execute("UPDATE stock SET fisico=40, separado=0 WHERE producto_id=?", (producto,))
        cliente = conn.execute("""SELECT c.id FROM clientes c JOIN usuarios u ON c.usuario_id=u.id
                                   WHERE u.email='cliente1@demo.pe'""").fetchone()["id"]
        supervisor = conn.execute("SELECT id FROM usuarios WHERE email=?", (seed.TRABAJADOR_EMAIL,)).fetchone()["id"]
        ahora = datetime(2026, 12, 10, 9)
        for orden in ORDENES:
            cot = motor.crear_cotizacion(conn, cliente, [{"sku": sku, "cantidad": 10}], ahora)
            solicitud = motor.solicitar_credito(conn, cliente, cot["cotizacion_id"], 15, ahora)
            aprobacion = motor.resolver_escalamiento(conn, solicitud["escalamiento_id"], supervisor,
                                                     "APROBAR", params={"dias": 15}, ahora=ahora)
            pedido = motor.registrar_oc(conn, cliente, aprobacion["nueva_cotizacion_id"], orden,
                                        [{"sku": sku, "cantidad": 10, "precio_unitario": 25}],
                                        ahora, medio_pago="CREDITO_15")
            if pedido["estado"] != "ACEPTADO":
                raise RuntimeError(f"Comercial no aceptó el pedido {orden} en la base de ensayo.")
            print(f"{orden} · pedido comercial aceptado")


def preparar_logistica(url):
    demo = FuentesDemo()
    for orden, (_, guia) in ORDENES.items():
        documento = demo.guia(guia)
        items = [{**i, "cantidad": int(i["cantidad"]), "precio": 25} for i in documento["items"]]
        for datos in [
            {"tipo": "oc", "id_orden": orden, "fecha_orden": "2026-12-10", "fecha_entrega": "2026-12-10",
             "cliente_nombre": "Cliente de prueba", "items": items},
            {"tipo": "guia", **documento, "items": items, "cliente_nombre": "Cliente de prueba",
             "placa": "DEMO", "conductor": "Transportista de prueba"},
        ]:
            req = Request(url.rstrip("/") + "/api/pdf/confirmar", method="POST",
                          headers={"Content-Type": "application/json"},
                          data=json.dumps({"datos": datos}).encode())
            with urlopen(req, timeout=5) as response:
                print(json.load(response)["mensaje"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    destino = parser.add_mutually_exclusive_group(required=True)
    destino.add_argument("--comercial", type=Path, help="Base SQLite nueva, exclusiva del ensayo.")
    destino.add_argument("--logistica", help="URL de una instancia local de Logística dedicada al ensayo.")
    args = parser.parse_args()
    if args.comercial:
        preparar_comercial(args.comercial)
    else:
        from urllib.parse import urlsplit
        if urlsplit(args.logistica).hostname not in ("localhost", "127.0.0.1", "::1"):
            parser.error("Usa una instancia local de prueba.")
        preparar_logistica(args.logistica)
