"""Carga inicial de los datos del sistema.

Uso:  python -m app.seed
Es idempotente: se puede ejecutar varias veces sin duplicar datos.
Modo demo: catálogo, precios, stock y cuentas sintéticos.
Modo empresa: catálogo de productos SEGCAL; precios pendientes y stock ficticio de pruebas.
Las cuentas y clientes creados para la demo siempre son sintéticos.
"""
import csv
from datetime import datetime

from . import config
from .db import conectar, inicializar, transaccion
from .limpieza_demo import aplicar_limpieza_chat_selector, aplicar_limpieza_ejemplos
from .motor_reglas import precio_de_lista
from .seguridad import hashear

TRABAJADOR_EMAIL = "supervisor@segcal-demo.pe"  # se conserva el identificador de compatibilidad para pruebas y guías
ASESOR_EMAIL = "asesor@segcal-demo.pe"


def _leer(nombre):
    with open(config.RAIZ / "data" / nombre, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def sembrar(conn, password=None, modo="demo"):
    password = password or config.SEED_PASSWORD
    _sembrar_datos(conn, modo)
    _sembrar_usuarios(conn, password)


def asegurar_cuentas_internas(conn, password=None):
    """Crea cuentas demo de supervisor/asesor si faltan, sin volver a sembrar productos."""
    password = password or config.SEED_PASSWORD
    ahora = datetime.now().replace(microsecond=0).isoformat(timespec="seconds")
    with transaccion(conn):
        conn.execute("INSERT OR IGNORE INTO usuarios(email,password_hash,rol,creado) VALUES (?,?, 'supervisor',?)",
                     (TRABAJADOR_EMAIL, hashear(password), ahora))
        conn.execute("INSERT OR IGNORE INTO usuarios(email,password_hash,rol,creado) VALUES (?,?, 'asesor',?)",
                     (ASESOR_EMAIL, hashear(password), ahora))


def _sembrar_datos(conn, modo):
    if modo == "empresa":
        _sembrar_catalogo_empresa(conn)
    elif modo == "logistica_demo":
        _sembrar_catalogo_logistica_demo(conn)
    elif modo == "demo_completo":
        _sembrar_catalogo_demo_completo(conn)
    else:
        _sembrar_catalogo_demo(conn)


def _sembrar_catalogo_demo(conn):
    with transaccion(conn):
        for p in _leer("catalogo_sintetico.csv"):
            costo = float(p["costo"])
            conn.execute(
                "INSERT OR IGNORE INTO productos(sku,codigo_fuente,descripcion,categoria,talla,unidad,costo,precio_lista,sintetico)"
                " VALUES (?,?,?,?,?,?,?,?,1)",
                (p["sku"], p["sku"], p["descripcion"], p["categoria"], p["talla"], p["unidad"], costo, precio_de_lista(costo)),
            )
        for s in _leer("stock_inicial.csv"):
            pid = conn.execute("SELECT id FROM productos WHERE sku=?", (s["sku"],)).fetchone()["id"]
            conn.execute("INSERT OR IGNORE INTO stock(producto_id,fisico,separado,minimo,sintetico) VALUES (?,?,?,5,1)",
                         (pid, int(s["fisico"]), int(s["separado"])))


def _sembrar_catalogo_demo_completo(conn):
    """Añade catálogo y stock demo ampliados; INSERT OR IGNORE conserva registros ya probados."""
    with transaccion(conn):
        for p in _leer("catalogo_demo_completo.csv"):
            costo = float(p["costo"]) if p.get("costo") else None
            precio = float(p["precio_lista"]) if p.get("precio_lista") else precio_de_lista(costo)
            conn.execute(
                "INSERT OR IGNORE INTO productos(sku,codigo_fuente,descripcion,categoria,talla,unidad,costo,precio_lista,sintetico)"
                " VALUES (?,?,?,?,?,?,?,?,1)",
                (p["sku"], p["codigo_fuente"], p["descripcion"], p["categoria"], p["talla"], p["unidad"], costo, precio),
            )
        for s in _leer("stock_demo_completo.csv"):
            pid = conn.execute("SELECT id FROM productos WHERE sku=?", (s["sku"],)).fetchone()["id"]
            conn.execute("INSERT OR IGNORE INTO stock(producto_id,fisico,separado,minimo,sintetico) VALUES (?,?,?,5,1)",
                         (pid, int(s["fisico"]), int(s["separado"])))


def ampliar_catalogo_demo(conn):
    """Migra de forma aditiva una base que ya usa el modo demo."""
    _sembrar_catalogo_demo_completo(conn)


def _sembrar_catalogo_empresa(conn):
    ruta = config.CATALOGO_EMPRESA_PATH
    if not ruta.is_file():
        raise FileNotFoundError(f"No se encontró el catálogo local de SEGCAL: {ruta}")
    with ruta.open(newline="", encoding="utf-8-sig") as f:
        filas = list(csv.DictReader(f))
    if not filas:
        raise ValueError("El catálogo local de SEGCAL está vacío.")
    with transaccion(conn):
        for p in filas:
            precio = float(p["precio_lista"]) if p.get("precio_lista") else None
            costo = float(p["costo"]) if p.get("costo") else None
            conn.execute(
                "INSERT OR IGNORE INTO productos(sku,codigo_fuente,descripcion,categoria,talla,unidad,costo,precio_lista,sintetico)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (p["sku"], p["codigo_fuente"], p["descripcion"], p["categoria"], p["talla"], p["unidad"],
                 costo, precio, int(p["producto_sintetico"])),
            )
            pid = conn.execute("SELECT id FROM productos WHERE sku=?", (p["sku"],)).fetchone()["id"]
            conn.execute("INSERT OR IGNORE INTO stock(producto_id,fisico,separado,minimo,sintetico) VALUES (?,?,0,?,?)",
                         (pid, int(p["stock"]), int(p["stock_minimo"]), int(p["stock_sintetico"])))


def _sembrar_catalogo_logistica_demo(conn):
    """Catálogo coincidente con Logística, con precios y stock local solo sintéticos."""
    with transaccion(conn):
        for p in _leer("catalogo_logistica_demo.csv"):
            costo = float(p["costo"]) if p.get("costo") else None
            precio = float(p["precio_lista"]) if p.get("precio_lista") else precio_de_lista(costo)
            conn.execute(
                "INSERT OR IGNORE INTO productos(sku,codigo_fuente,descripcion,categoria,talla,unidad,costo,precio_lista,sintetico)"
                " VALUES (?,?,?,?,?,?,?,?,1)",
                (p["sku"], p["codigo_fuente"], p["descripcion"], p["categoria"], p["talla"], p["unidad"], costo, precio),
            )
        for s in _leer("stock_logistica_demo.csv"):
            pid = conn.execute("SELECT id FROM productos WHERE sku=?", (s["sku"],)).fetchone()["id"]
            conn.execute("INSERT OR IGNORE INTO stock(producto_id,fisico,separado,minimo,sintetico) VALUES (?,?,?,5,1)",
                         (pid, int(s["fisico"]), int(s["separado"])))


def _sembrar_usuarios(conn, password):
    ahora = datetime.now().replace(microsecond=0).isoformat(timespec="seconds")
    with transaccion(conn):
        conn.execute("INSERT OR IGNORE INTO usuarios(email,password_hash,rol,creado) VALUES (?,?, 'supervisor', ?)",
                     (TRABAJADOR_EMAIL, hashear(password), ahora))
        conn.execute("INSERT OR IGNORE INTO usuarios(email,password_hash,rol,creado) VALUES (?,?, 'asesor', ?)",
                     (ASESOR_EMAIL, hashear(password), ahora))
        for c in _leer("clientes_sinteticos.csv"):
            if conn.execute("SELECT 1 FROM usuarios WHERE email=?", (c["email"],)).fetchone():
                continue
            uid = conn.execute("INSERT INTO usuarios(email,password_hash,rol,creado) VALUES (?,?, 'cliente', ?)",
                               (c["email"], hashear(password), ahora)).lastrowid
            conn.execute(
                "INSERT INTO clientes(usuario_id,empresa,ruc,direccion,telefono,representante,sintetico)"
                " VALUES (?,?,?,?,?,?,1)",
                (uid, c["empresa"], c["ruc"], c["direccion"], c["telefono"], c["representante"]),
            )


if __name__ == "__main__":
    conexion = conectar()
    inicializar(conexion)
    _sembrar_datos(conexion, config.MODO_DATOS)
    _sembrar_usuarios(conexion, config.SEED_PASSWORD)
    aplicar_limpieza_ejemplos(conexion)
    aplicar_limpieza_chat_selector(conexion)
    print(f"Base creada en {config.DB_PATH}")
    print(f"Supervisor demo: {TRABAJADOR_EMAIL} | Asesor demo: {ASESOR_EMAIL} | Clientes demo: cliente1@demo.pe, cliente2@demo.pe")
    print("Contraseña de demostración: ver SEED_PASSWORD en .env (por defecto, la indicada en .env.example)")
