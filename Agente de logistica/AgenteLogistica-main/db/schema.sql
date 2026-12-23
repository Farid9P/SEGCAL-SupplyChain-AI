-- Esquema PostgreSQL del agente de Logística (SEGCAL)
-- Clave del producto: (id_producto, descripcion) porque los ID se repiten.
-- Estados (pendiente/parcial/completo/vencido) y saldo se CALCULAN, no se guardan.

CREATE TABLE IF NOT EXISTS productos (
    id_producto TEXT NOT NULL,
    descripcion TEXT NOT NULL,
    categoria   TEXT,
    PRIMARY KEY (id_producto, descripcion)
);

CREATE TABLE IF NOT EXISTS inventario (
    id_producto  TEXT NOT NULL,
    descripcion  TEXT NOT NULL,
    stock_actual NUMERIC NOT NULL DEFAULT 0,
    stock_minimo NUMERIC,
    fecha_carga  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (id_producto, descripcion)
);

CREATE TABLE IF NOT EXISTS proveedores (
    ruc        TEXT PRIMARY KEY,
    nombre     TEXT NOT NULL,
    plazo_dias INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS producto_proveedor (
    id_producto   TEXT NOT NULL,
    descripcion   TEXT NOT NULL,
    ruc_proveedor TEXT NOT NULL REFERENCES proveedores(ruc),
    rol           TEXT NOT NULL CHECK (rol IN ('principal','alterno')),
    PRIMARY KEY (id_producto, descripcion, ruc_proveedor)
);

CREATE TABLE IF NOT EXISTS pedidos (
    id_orden               TEXT PRIMARY KEY,          -- 2026-002393
    cliente_ruc            TEXT,
    cliente_nombre         TEXT,
    fecha_orden            DATE,
    fecha_entrega_original DATE NOT NULL
);

CREATE TABLE IF NOT EXISTS pedido_items (
    id          SERIAL PRIMARY KEY,
    id_orden    TEXT NOT NULL REFERENCES pedidos(id_orden) ON DELETE CASCADE,
    id_producto TEXT NOT NULL,
    descripcion TEXT NOT NULL,
    cantidad    NUMERIC NOT NULL,
    unidad      TEXT,
    precio      NUMERIC
);

ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS trazabilidad_comercial JSONB;
ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS datos_entrega JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE pedidos ALTER COLUMN fecha_entrega_original DROP NOT NULL;

CREATE TABLE IF NOT EXISTS reprogramaciones (
    id            SERIAL PRIMARY KEY,
    id_orden      TEXT NOT NULL REFERENCES pedidos(id_orden) ON DELETE CASCADE,
    fecha_nueva   DATE NOT NULL,
    acordado_por  TEXT,
    fecha_acuerdo TIMESTAMPTZ,
    motivo        TEXT,
    origen        TEXT NOT NULL DEFAULT 'manual',     -- 'agente de Ventas' | 'manual'
    id_evento     TEXT
);

CREATE TABLE IF NOT EXISTS guias (
    id_guia        TEXT PRIMARY KEY,
    id_orden       TEXT NOT NULL REFERENCES pedidos(id_orden) ON DELETE CASCADE,
    fecha_traslado DATE NOT NULL,
    cliente_ruc    TEXT,
    cliente_nombre TEXT,
    placa          TEXT,
    conductor      TEXT
);

CREATE TABLE IF NOT EXISTS guia_items (
    id          SERIAL PRIMARY KEY,
    id_guia     TEXT NOT NULL REFERENCES guias(id_guia) ON DELETE CASCADE,
    id_producto TEXT NOT NULL,
    descripcion TEXT NOT NULL,
    cantidad    NUMERIC NOT NULL,
    unidad      TEXT
);

CREATE TABLE IF NOT EXISTS compras_proveedor (
    id_compra       SERIAL PRIMARY KEY,
    fecha_compra    DATE NOT NULL,
    ruc_proveedor   TEXT NOT NULL REFERENCES proveedores(ruc),
    id_producto     TEXT NOT NULL,
    descripcion     TEXT NOT NULL,
    cantidad        NUMERIC NOT NULL,
    fecha_prometida DATE NOT NULL,
    fecha_recepcion DATE,
    sintetico       BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS alertas (
    id         SERIAL PRIMARY KEY,
    tipo       TEXT NOT NULL,          -- 'entrega' | 'stock'
    referencia TEXT NOT NULL,          -- id_orden | 'id_producto|descripcion'
    nivel      TEXT NOT NULL,
    mensaje    TEXT,
    creada_en  TIMESTAMPTZ NOT NULL DEFAULT now(),
    enviada_en TIMESTAMPTZ,
    estado     TEXT NOT NULL DEFAULT 'activa'   -- 'activa' | 'resuelta'
);
CREATE INDEX IF NOT EXISTS ix_alertas_ref ON alertas (tipo, referencia, id DESC);

ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS por_despachar BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE guias ADD COLUMN IF NOT EXISTS despachada BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE guias ADD COLUMN IF NOT EXISTS traslado JSONB NOT NULL DEFAULT '{}';
CREATE UNIQUE INDEX IF NOT EXISTS ix_guia_pendiente_por_orden ON guias (id_orden) WHERE NOT despachada;
CREATE TABLE IF NOT EXISTS guias_anuladas (
    id_guia TEXT PRIMARY KEY,
    id_orden TEXT NOT NULL,
    anulada_en TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE compras_proveedor ADD COLUMN IF NOT EXISTS id_orden TEXT REFERENCES pedidos(id_orden) ON DELETE SET NULL;
ALTER TABLE compras_proveedor ADD COLUMN IF NOT EXISTS referencia_operacion TEXT UNIQUE;

CREATE TABLE IF NOT EXISTS destinatarios (
    id       SERIAL PRIMARY KEY,
    nombre   TEXT NOT NULL,
    telefono TEXT NOT NULL,
    activo   BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS bitacora (
    id         SERIAL PRIMARY KEY,
    fecha_hora TIMESTAMPTZ NOT NULL DEFAULT now(),
    usuario    TEXT NOT NULL DEFAULT 'logistica',
    accion     TEXT NOT NULL,
    detalle    TEXT
);

CREATE TABLE IF NOT EXISTS eventos (
    id_evento  TEXT PRIMARY KEY,
    tipo       TEXT NOT NULL,
    origen     TEXT NOT NULL,
    destino    TEXT NOT NULL,
    contenido  JSONB NOT NULL DEFAULT '{}',
    estado     TEXT NOT NULL DEFAULT 'pendiente',   -- pendiente | procesado | rechazado
    detalle    TEXT,
    fecha_hora TIMESTAMPTZ NOT NULL DEFAULT now()
);


ALTER TABLE guias ADD COLUMN IF NOT EXISTS origen TEXT NOT NULL DEFAULT 'pdf';
CREATE TABLE IF NOT EXISTS movimientos_inventario (
    id SERIAL PRIMARY KEY,
    fecha TIMESTAMP NOT NULL DEFAULT now(),
    id_producto TEXT NOT NULL,
    descripcion TEXT NOT NULL,
    cantidad NUMERIC NOT NULL,
    tipo TEXT NOT NULL,
    id_orden TEXT,
    id_guia TEXT,
    usuario TEXT
);

CREATE TABLE IF NOT EXISTS avisos_flota (
    id BIGINT PRIMARY KEY,
    contenido JSONB NOT NULL,
    recibido TIMESTAMPTZ NOT NULL DEFAULT now()
);
