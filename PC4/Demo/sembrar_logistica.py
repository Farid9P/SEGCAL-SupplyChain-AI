"""Inventario ficticio de la instancia aislada de la PC4."""
from backend.basedatos import conexion, iniciar


if __name__ == "__main__":
    iniciar()
    with conexion() as db:
        producto = ("B86025321", "GUANTE NITRILO 18 PUL (LARGO)VERDE T8")
        db.execute("INSERT INTO productos(id_producto,descripcion,categoria) VALUES (%s,%s,'Guantes') "
                   "ON CONFLICT DO NOTHING", producto)
        db.execute("INSERT INTO inventario(id_producto,descripcion,stock_actual,stock_minimo)"
                   " VALUES (%s,%s,40,5) ON CONFLICT DO NOTHING", producto)
        for ruc, nombre, plazo, rol in (
            ("20000000101", "Suministros Demo", 2, "principal"),
            ("20000000102", "Distribuidora Demo", 4, "alterno"),
        ):
            db.execute("INSERT INTO proveedores(ruc,nombre,plazo_dias) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                       (ruc, nombre, plazo))
            db.execute("INSERT INTO producto_proveedor(id_producto,descripcion,ruc_proveedor,rol) "
                       "VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING", (*producto, ruc, rol))
