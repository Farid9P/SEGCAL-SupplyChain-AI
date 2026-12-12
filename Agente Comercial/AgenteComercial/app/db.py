"""SQLite: conexión, transacciones y esquema."""
import contextlib
import sqlite3
import uuid

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS usuarios (
    id INTEGER PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    rol TEXT NOT NULL CHECK (rol IN ('cliente','asesor','supervisor')),
    activo INTEGER NOT NULL DEFAULT 1,
    creado TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS migraciones_aplicadas (
    version TEXT PRIMARY KEY,
    aplicado_en TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS controles_comerciales (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    solicitudes_descuento_habilitadas INTEGER NOT NULL DEFAULT 1 CHECK (solicitudes_descuento_habilitadas IN (0,1)),
    solicitudes_credito_habilitadas INTEGER NOT NULL DEFAULT 1 CHECK (solicitudes_credito_habilitadas IN (0,1)),
    actualizado_por INTEGER REFERENCES usuarios(id),
    actualizado_en TEXT
);
INSERT OR IGNORE INTO controles_comerciales (id) VALUES (1);
CREATE TABLE IF NOT EXISTS clientes (
    id INTEGER PRIMARY KEY,
    usuario_id INTEGER NOT NULL UNIQUE REFERENCES usuarios(id),
    empresa TEXT NOT NULL,
    ruc TEXT NOT NULL,
    direccion TEXT NOT NULL,
    telefono TEXT NOT NULL,
    representante TEXT NOT NULL,
    correo_contacto TEXT NOT NULL DEFAULT '',
    es_visitante INTEGER NOT NULL DEFAULT 0 CHECK (es_visitante IN (0,1)),
    acepta_contacto INTEGER NOT NULL DEFAULT 0 CHECK (acepta_contacto IN (0,1)),
    consentimiento_en TEXT,
    condicion_pago TEXT NOT NULL DEFAULT 'contado',
    sintetico INTEGER NOT NULL DEFAULT 0,
    archivado INTEGER NOT NULL DEFAULT 0 CHECK (archivado IN (0,1))
);
CREATE TABLE IF NOT EXISTS productos (
    id INTEGER PRIMARY KEY,
    sku TEXT NOT NULL UNIQUE,
    codigo_fuente TEXT,
    descripcion TEXT NOT NULL,
    categoria TEXT NOT NULL,
    talla TEXT NOT NULL,
    unidad TEXT NOT NULL,
    costo REAL CHECK (costo IS NULL OR costo > 0),
    precio_lista REAL CHECK (precio_lista IS NULL OR precio_lista > 0),
    activo INTEGER NOT NULL DEFAULT 1,
    sintetico INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS stock (
    producto_id INTEGER PRIMARY KEY REFERENCES productos(id),
    fisico INTEGER NOT NULL CHECK (fisico >= 0),
    separado INTEGER NOT NULL DEFAULT 0 CHECK (separado >= 0),
    minimo INTEGER NOT NULL DEFAULT 0 CHECK (minimo >= 0),
    sintetico INTEGER NOT NULL DEFAULT 1,
    CHECK (separado <= fisico)
);
CREATE TABLE IF NOT EXISTS cotizaciones (
    id INTEGER PRIMARY KEY,
    numero TEXT NOT NULL,
    version INTEGER NOT NULL,
    cliente_id INTEGER NOT NULL REFERENCES clientes(id),
    estado TEXT NOT NULL CHECK (estado IN ('VIGENTE','VENCIDA','SUPERSEDIDA','CONVERTIDA','EXPIRADA')),
    creado TEXT NOT NULL,
    vigente_hasta TEXT NOT NULL,
    descuento_pct REAL NOT NULL DEFAULT 0,
    condicion_pago TEXT NOT NULL DEFAULT 'contado',
    dias_credito INTEGER,
    aprobacion_ref INTEGER,
    subtotal REAL NOT NULL,
    total REAL NOT NULL,
    UNIQUE (numero, version)
);
CREATE TABLE IF NOT EXISTS cotizacion_items (
    id INTEGER PRIMARY KEY,
    cotizacion_id INTEGER NOT NULL REFERENCES cotizaciones(id),
    producto_id INTEGER NOT NULL REFERENCES productos(id),
    cantidad INTEGER NOT NULL CHECK (cantidad > 0),
    precio_unitario REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS pedidos (
    id INTEGER PRIMARY KEY,
    codigo TEXT NOT NULL DEFAULT '',
    cotizacion_id INTEGER NOT NULL REFERENCES cotizaciones(id),
    cliente_id INTEGER NOT NULL REFERENCES clientes(id),
    oc_ref TEXT NOT NULL,
    estado TEXT NOT NULL CHECK (estado IN ('EN_VALIDACION','ACEPTADO','ALTERNATIVA_PENDIENTE',
        'ALTERNATIVA_PROPUESTA','ACEPTADO_PARCIAL','RECHAZADO','CANCELADO')),
    medio_pago TEXT NOT NULL DEFAULT 'PENDIENTE' CHECK (medio_pago IN ('TARJETA','EFECTIVO','CREDITO_15','CREDITO_30','PENDIENTE')),
    motivo TEXT,
    entrega_json TEXT NOT NULL DEFAULT '{}',
    alternativa_tipo TEXT NOT NULL DEFAULT '' CHECK (alternativa_tipo IN ('','PARCIAL','ESPERA')),
    alternativas_rechazadas INTEGER NOT NULL DEFAULT 0 CHECK (alternativas_rechazadas >= 0),
    creado TEXT NOT NULL,
    actualizado TEXT NOT NULL,
    UNIQUE (cliente_id, oc_ref)
);
CREATE TABLE IF NOT EXISTS entregas_por_confirmar (
    id INTEGER PRIMARY KEY,
    cliente_id INTEGER NOT NULL REFERENCES clientes(id) ON DELETE CASCADE,
    cotizacion_id INTEGER NOT NULL REFERENCES cotizaciones(id) ON DELETE CASCADE,
    oc_ref TEXT NOT NULL,
    items TEXT NOT NULL,
    medio_pago TEXT NOT NULL,
    entrega TEXT NOT NULL,
    correccion TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    pedido_id INTEGER REFERENCES pedidos(id) ON DELETE SET NULL,
    UNIQUE (cliente_id, oc_ref)
);
CREATE TABLE IF NOT EXISTS historial_estimaciones_entrega (
    id INTEGER PRIMARY KEY,
    cliente_id INTEGER NOT NULL REFERENCES clientes(id) ON DELETE CASCADE,
    cotizacion_id INTEGER REFERENCES cotizaciones(id) ON DELETE CASCADE,
    pedido_id INTEGER REFERENCES pedidos(id) ON DELETE CASCADE,
    fecha_desde TEXT NOT NULL,
    fecha_hasta TEXT NOT NULL,
    motivo TEXT NOT NULL,
    actor_id INTEGER NOT NULL REFERENCES usuarios(id),
    actor_rol TEXT NOT NULL CHECK (actor_rol IN ('asesor','supervisor')),
    creado TEXT NOT NULL,
    CHECK ((cotizacion_id IS NOT NULL) != (pedido_id IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS idx_entrega_cotizacion_historial
    ON historial_estimaciones_entrega(cotizacion_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_entrega_pedido_historial
    ON historial_estimaciones_entrega(pedido_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_entrega_cliente_historial
    ON historial_estimaciones_entrega(cliente_id, id DESC);
CREATE TABLE IF NOT EXISTS pedido_items (
    id INTEGER PRIMARY KEY,
    pedido_id INTEGER NOT NULL REFERENCES pedidos(id),
    producto_id INTEGER NOT NULL REFERENCES productos(id),
    cantidad INTEGER NOT NULL CHECK (cantidad > 0),
    separado INTEGER NOT NULL DEFAULT 0 CHECK (separado >= 0),
    faltante INTEGER NOT NULL DEFAULT 0 CHECK (faltante >= 0)
);
CREATE TABLE IF NOT EXISTS notificaciones (
    id INTEGER PRIMARY KEY,
    cliente_id INTEGER NOT NULL REFERENCES clientes(id) ON DELETE CASCADE,
    tipo TEXT NOT NULL,
    titulo TEXT NOT NULL,
    mensaje TEXT NOT NULL,
    cotizacion_id INTEGER REFERENCES cotizaciones(id) ON DELETE SET NULL,
    pedido_id INTEGER REFERENCES pedidos(id) ON DELETE SET NULL,
    creada TEXT NOT NULL,
    leida INTEGER NOT NULL DEFAULT 0 CHECK (leida IN (0,1))
);
CREATE INDEX IF NOT EXISTS idx_notificaciones_cliente_fecha
    ON notificaciones(cliente_id, creada DESC, id DESC);
CREATE TABLE IF NOT EXISTS notificaciones_internas (
    id INTEGER PRIMARY KEY,
    usuario_id INTEGER NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    cliente_id INTEGER REFERENCES clientes(id) ON DELETE SET NULL,
    tipo TEXT NOT NULL,
    titulo TEXT NOT NULL,
    mensaje TEXT NOT NULL,
    objeto_tipo TEXT NOT NULL DEFAULT '',
    objeto_id INTEGER,
    creada TEXT NOT NULL,
    leida INTEGER NOT NULL DEFAULT 0 CHECK (leida IN (0,1))
);
CREATE INDEX IF NOT EXISTS idx_notif_internas_usuario_fecha
    ON notificaciones_internas(usuario_id, leida, creada DESC, id DESC);
CREATE TABLE IF NOT EXISTS solicitudes_reposicion (
    id INTEGER PRIMARY KEY,
    codigo TEXT NOT NULL UNIQUE,
    producto_id INTEGER NOT NULL REFERENCES productos(id),
    cantidad INTEGER NOT NULL CHECK (cantidad > 0),
    motivo TEXT NOT NULL DEFAULT '',
    estado TEXT NOT NULL DEFAULT 'SOLICITADA' CHECK (estado IN ('SOLICITADA','EN_GESTION','RECIBIDA','RECHAZADA')),
    solicitada_por INTEGER NOT NULL REFERENCES usuarios(id),
    creada TEXT NOT NULL,
    actualizada TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reposicion_estado_fecha ON solicitudes_reposicion(estado, creada DESC, id DESC);
CREATE TABLE IF NOT EXISTS senales_agentes (
    agente TEXT NOT NULL CHECK (agente IN ('LOGISTICA')),
    referencia TEXT NOT NULL,
    estado TEXT NOT NULL,
    resumen TEXT NOT NULL DEFAULT '',
    fuente TEXT NOT NULL CHECK (fuente IN ('LOGISTICA','ORQUESTADOR','LOCAL_SINTETICO')),
    consultada_en TEXT NOT NULL,
    PRIMARY KEY (agente, referencia)
);
CREATE TABLE IF NOT EXISTS integraciones_logistica (
    id INTEGER PRIMARY KEY,
    tipo TEXT NOT NULL CHECK (tipo IN ('PEDIDO','REPOSICION')),
    referencia TEXT NOT NULL,
    evento_id TEXT NOT NULL UNIQUE,
    estado TEXT NOT NULL DEFAULT 'PENDIENTE' CHECK (estado IN ('PENDIENTE','ENVIADO')),
    intentos INTEGER NOT NULL DEFAULT 0,
    ultimo_error TEXT NOT NULL DEFAULT '',
    externo_id TEXT NOT NULL DEFAULT '',
    creado TEXT NOT NULL,
    actualizado TEXT NOT NULL,
    UNIQUE(tipo, referencia)
);
CREATE TABLE IF NOT EXISTS escalamientos (
    id INTEGER PRIMARY KEY,
    tipo TEXT NOT NULL,
    cliente_id INTEGER REFERENCES clientes(id),
    cotizacion_id INTEGER REFERENCES cotizaciones(id),
    pedido_id INTEGER REFERENCES pedidos(id),
    motivo TEXT NOT NULL,
    evidencia TEXT NOT NULL DEFAULT '{}',
    payload TEXT NOT NULL DEFAULT '{}',
    estado TEXT NOT NULL DEFAULT 'ABIERTO' CHECK (estado IN ('ABIERTO','RESUELTO')),
    decision TEXT,
    nota TEXT,
    resuelto_por INTEGER REFERENCES usuarios(id),
    creado TEXT NOT NULL,
    resuelto_en TEXT
);
CREATE TABLE IF NOT EXISTS bitacora (
    id INTEGER PRIMARY KEY,
    fecha TEXT NOT NULL,
    actor TEXT NOT NULL,
    accion TEXT NOT NULL,
    objeto TEXT NOT NULL,
    resultado TEXT NOT NULL,
    detalle TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS chat_estado (
    cliente_id INTEGER PRIMARY KEY REFERENCES clientes(id),
    estado TEXT NOT NULL DEFAULT 'MENU',
    datos TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS mensajes_chat (
    id INTEGER PRIMARY KEY,
    cliente_id INTEGER NOT NULL REFERENCES clientes(id),
    rol TEXT NOT NULL CHECK (rol IN ('cliente','bot')),
    texto TEXT NOT NULL,
    fecha TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS asesor_chat_estado (
    asesor_id INTEGER NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    cliente_id INTEGER NOT NULL REFERENCES clientes(id) ON DELETE CASCADE,
    estado TEXT NOT NULL DEFAULT 'MENU',
    datos TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (asesor_id, cliente_id)
);
CREATE TABLE IF NOT EXISTS mensajes_chat_asesor (
    id INTEGER PRIMARY KEY,
    asesor_id INTEGER NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    cliente_id INTEGER NOT NULL REFERENCES clientes(id) ON DELETE CASCADE,
    rol TEXT NOT NULL CHECK (rol IN ('asesor','bot')),
    texto TEXT NOT NULL,
    fecha TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chat_asesor_historial
    ON mensajes_chat_asesor(asesor_id, cliente_id, id DESC);
CREATE TABLE IF NOT EXISTS mensajes_cliente_asesor (
    id INTEGER PRIMARY KEY,
    cliente_id INTEGER NOT NULL REFERENCES clientes(id) ON DELETE CASCADE,
    autor_id INTEGER NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    autor_rol TEXT NOT NULL CHECK (autor_rol IN ('cliente','asesor')),
    texto TEXT NOT NULL CHECK (length(trim(texto)) BETWEEN 1 AND 1000),
    fecha TEXT NOT NULL,
    leido INTEGER NOT NULL DEFAULT 0 CHECK (leido IN (0,1))
);
CREATE INDEX IF NOT EXISTS idx_cliente_asesor_mensajes
    ON mensajes_cliente_asesor(cliente_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_asesor_mensajes_no_leidos
    ON mensajes_cliente_asesor(autor_rol, leido, cliente_id);
CREATE TABLE IF NOT EXISTS asesor_chat_selector_estado (
    asesor_id INTEGER PRIMARY KEY REFERENCES usuarios(id) ON DELETE CASCADE,
    estado TEXT NOT NULL DEFAULT 'BUSCAR_CLIENTE',
    datos TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS mensajes_chat_asesor_selector (
    id INTEGER PRIMARY KEY,
    asesor_id INTEGER NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    rol TEXT NOT NULL CHECK (rol IN ('asesor','bot')),
    texto TEXT NOT NULL,
    fecha TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chat_asesor_selector_historial
    ON mensajes_chat_asesor_selector(asesor_id, id DESC);
CREATE TABLE IF NOT EXISTS documentos_pdf (
    id INTEGER PRIMARY KEY,
    cliente_id INTEGER NOT NULL REFERENCES clientes(id) ON DELETE CASCADE,
    tipo TEXT NOT NULL CHECK (tipo IN ('OT_CLIENTE','COTIZACION')),
    nombre_original TEXT NOT NULL,
    clave_archivo TEXT NOT NULL UNIQUE,
    tamano INTEGER NOT NULL CHECK (tamano > 0),
    sha256 TEXT NOT NULL,
    resumen TEXT NOT NULL DEFAULT '{}',
    cotizacion_id INTEGER REFERENCES cotizaciones(id) ON DELETE SET NULL,
    pedido_id INTEGER REFERENCES pedidos(id) ON DELETE SET NULL,
    subido_por_rol TEXT NOT NULL CHECK (subido_por_rol IN ('visitante','cliente','asesor','supervisor')),
    usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
    creado TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_documentos_pdf_cliente_fecha
    ON documentos_pdf(cliente_id, creado DESC, id DESC);
CREATE TABLE IF NOT EXISTS solicitudes_visitante (
    id INTEGER PRIMARY KEY,
    folio TEXT NOT NULL UNIQUE,
    empresa TEXT NOT NULL,
    ruc TEXT NOT NULL,
    direccion TEXT NOT NULL,
    telefono TEXT NOT NULL,
    representante TEXT NOT NULL,
    correo TEXT NOT NULL,
    items TEXT NOT NULL,
    acepta_contacto INTEGER NOT NULL DEFAULT 0 CHECK (acepta_contacto IN (0,1)),
    estado TEXT NOT NULL DEFAULT 'NUEVA' CHECK (estado IN ('NUEVA','ATENDIDA')),
    creado TEXT NOT NULL,
    atendido_en TEXT,
    atendido_por INTEGER REFERENCES usuarios(id)
);
"""


def conectar(path=None):
    conn = sqlite3.connect(path or config.DB_PATH, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextlib.contextmanager
def transaccion(conn):
    """BEGIN IMMEDIATE ... COMMIT; si algo falla, ROLLBACK completo."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def inicializar(conn):
    conn.executescript(SCHEMA)
    # Migra el antiguo rol operativo a supervisor sin perder IDs ni registros asociados.
    sql_usuarios = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='usuarios'").fetchone()["sql"]
    if "'trabajador'" in (sql_usuarios or ""):
        conn.execute("PRAGMA foreign_keys=OFF")
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("""CREATE TABLE usuarios_nuevo (
                id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL,
                rol TEXT NOT NULL CHECK (rol IN ('cliente','asesor','supervisor')),
                activo INTEGER NOT NULL DEFAULT 1, creado TEXT NOT NULL)""")
            conn.execute("""INSERT INTO usuarios_nuevo(id,email,password_hash,rol,activo,creado)
                SELECT id,email,password_hash,CASE rol WHEN 'trabajador' THEN 'supervisor' ELSE rol END,activo,creado
                FROM usuarios""")
            conn.execute("DROP TABLE usuarios")
            conn.execute("ALTER TABLE usuarios_nuevo RENAME TO usuarios")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.execute("PRAGMA foreign_keys=ON")
    # Migración aditiva para bases locales creadas antes del chat de visitantes.
    columnas = {r["name"] for r in conn.execute("PRAGMA table_info(clientes)").fetchall()}
    for nombre, definicion in (
        ("correo_contacto", "TEXT NOT NULL DEFAULT ''"),
        ("es_visitante", "INTEGER NOT NULL DEFAULT 0 CHECK (es_visitante IN (0,1))"),
        ("acepta_contacto", "INTEGER NOT NULL DEFAULT 0 CHECK (acepta_contacto IN (0,1))"),
        ("consentimiento_en", "TEXT"),
        ("archivado", "INTEGER NOT NULL DEFAULT 0 CHECK (archivado IN (0,1))"),
    ):
        if nombre not in columnas:
            conn.execute(f"ALTER TABLE clientes ADD COLUMN {nombre} {definicion}")

    # Fase 3: archivar cotizaciones anteriores cuando el cliente confirma una seleccionada.
    sql_cotizaciones = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='cotizaciones'").fetchone()["sql"]
    if "'EXPIRADA'" not in (sql_cotizaciones or ""):
        conn.execute("PRAGMA foreign_keys=OFF")
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("""CREATE TABLE cotizaciones_nueva (
                id INTEGER PRIMARY KEY, numero TEXT NOT NULL, version INTEGER NOT NULL,
                cliente_id INTEGER NOT NULL REFERENCES clientes(id),
                estado TEXT NOT NULL CHECK (estado IN ('VIGENTE','VENCIDA','SUPERSEDIDA','CONVERTIDA','EXPIRADA')),
                creado TEXT NOT NULL, vigente_hasta TEXT NOT NULL, descuento_pct REAL NOT NULL DEFAULT 0,
                condicion_pago TEXT NOT NULL DEFAULT 'contado', dias_credito INTEGER, aprobacion_ref INTEGER,
                subtotal REAL NOT NULL, total REAL NOT NULL, UNIQUE (numero, version))""")
            conn.execute("""INSERT INTO cotizaciones_nueva
                (id,numero,version,cliente_id,estado,creado,vigente_hasta,descuento_pct,condicion_pago,
                 dias_credito,aprobacion_ref,subtotal,total)
                SELECT id,numero,version,cliente_id,estado,creado,vigente_hasta,descuento_pct,condicion_pago,
                       dias_credito,aprobacion_ref,subtotal,total FROM cotizaciones""")
            conn.execute("DROP TABLE cotizaciones")
            conn.execute("ALTER TABLE cotizaciones_nueva RENAME TO cotizaciones")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.execute("PRAGMA foreign_keys=ON")

    columnas_pedidos = {r["name"] for r in conn.execute("PRAGMA table_info(pedidos)").fetchall()}
    if "medio_pago" not in columnas_pedidos:
        conn.execute("ALTER TABLE pedidos ADD COLUMN medio_pago TEXT NOT NULL DEFAULT 'PENDIENTE' "
                     "CHECK (medio_pago IN ('TARJETA','EFECTIVO','CREDITO_15','CREDITO_30','PENDIENTE'))")
    for nombre, definicion in (
        ("entrega_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("alternativa_tipo", "TEXT NOT NULL DEFAULT '' CHECK (alternativa_tipo IN ('','PARCIAL','ESPERA'))"),
        ("alternativas_rechazadas", "INTEGER NOT NULL DEFAULT 0 CHECK (alternativas_rechazadas >= 0)"),
    ):
        if nombre not in columnas_pedidos:
            conn.execute(f"ALTER TABLE pedidos ADD COLUMN {nombre} {definicion}")

    columnas_integracion = {r["name"] for r in conn.execute("PRAGMA table_info(integraciones_logistica)").fetchall()}
    if "evento_id" not in columnas_integracion:
        conn.execute("ALTER TABLE integraciones_logistica ADD COLUMN evento_id TEXT NOT NULL DEFAULT ''")
    pendientes_evento = conn.execute("SELECT id FROM integraciones_logistica WHERE evento_id='' ").fetchall()
    for fila in pendientes_evento:
        conn.execute("UPDATE integraciones_logistica SET evento_id=? WHERE id=?", (uuid.uuid4().hex, fila["id"]))
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_integraciones_evento_id ON integraciones_logistica(evento_id)")
    migracion = "pc4_trazabilidad_cotizacion_pedido"
    with transaccion(conn):
        if conn.execute("INSERT OR IGNORE INTO migraciones_aplicadas(version,aplicado_en) VALUES (?,datetime('now'))",
                        (migracion,)).rowcount:
            for fila in conn.execute("""SELECT i.id FROM integraciones_logistica i JOIN pedidos p
                                        ON CAST(p.id AS TEXT)=i.referencia
                                        WHERE i.tipo='PEDIDO' AND i.estado='ENVIADO'
                                        AND p.estado IN ('ACEPTADO','ACEPTADO_PARCIAL')""").fetchall():
                conn.execute("UPDATE integraciones_logistica SET estado='PENDIENTE',intentos=0,evento_id=? WHERE id=?",
                             (uuid.uuid4().hex, fila["id"]))

    # Amplía las fuentes de señales sin descartar las registradas por versiones previas.
    sql_senales = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='senales_agentes'").fetchone()["sql"]
    if "fuente IN ('LOGISTICA','ORQUESTADOR','LOCAL_SINTETICO')" not in (sql_senales or ""):
        conn.execute("PRAGMA foreign_keys=OFF")
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("""CREATE TABLE senales_agentes_nueva (
                agente TEXT NOT NULL CHECK (agente IN ('LOGISTICA')),
                referencia TEXT NOT NULL,
                estado TEXT NOT NULL,
                resumen TEXT NOT NULL DEFAULT '',
                fuente TEXT NOT NULL CHECK (fuente IN ('LOGISTICA','ORQUESTADOR','LOCAL_SINTETICO')),
                consultada_en TEXT NOT NULL,
                PRIMARY KEY (agente, referencia))""")
            conn.execute("INSERT INTO senales_agentes_nueva SELECT * FROM senales_agentes")
            conn.execute("DROP TABLE senales_agentes")
            conn.execute("ALTER TABLE senales_agentes_nueva RENAME TO senales_agentes")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.execute("PRAGMA foreign_keys=ON")
